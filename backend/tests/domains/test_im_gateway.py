import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.core.secrets import encrypt_secret
from app.domains.account.limiter import LoginLimited
from app.domains.account.models import LoginAttempt
from app.domains.base import utc_now
from app.domains.bot import schemas as bot_s
from app.domains.bot import store
from app.domains.im import actions, binding, gateway
from app.domains.im import settings as im_settings
from app.domains.im.adapters import telegram
from app.domains.im.adapters.base import Event, ImError
from app.domains.im.adapters.telegram import Telegram
from app.domains.im.models import ImBindCode, ImBinding, ImEvent, ImSetting
from app.domains.im.schemas import ImSettingUpdate
from app.domains.org.models import Organization, OrgMembership
from app.models import User
from tests.utils.migrations import migrate

pytestmark = pytest.mark.usefixtures("reset_login_attempts")

TOKEN = "12345:synthetic-token"


def principal(db: Session, org_id: UUID, employee_id: UUID) -> Principal:
    membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == org_id, OrgMembership.employee_id == employee_id
        )
    ).one()
    user = db.get(User, membership.user_id)
    assert user
    return get_org_principal(org_id, user, db)


def enable(db: Session, p: Principal) -> ImSetting:
    assert p.user_id
    row = ImSetting(
        org_id=p.org_id,
        platform="telegram",
        enabled=True,
        credentials=encrypt_secret(json.dumps({"bot_token": TOKEN})),
        bot_identity="12345",
        updated_by_user_id=p.user_id,
    )
    db.add(row)
    db.commit()
    return row


def event(
    org_id: UUID, message: str, *, user: str = "100", private: bool = True
) -> Event:
    return Event(org_id, "telegram", uuid4().hex, user, user, private, message)


@pytest.mark.parametrize("kind", ["document", "photo"])
def test_telegram_attachment_notice(
    demo: tuple, db: Session, telegram_server: dict, kind: str
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    setting = enable(db, p)
    telegram_server["updates"] = [
        {
            "update_id": 1,
            "message": {
                "from": {"id": 100, "is_bot": False},
                "chat": {"id": 100, "type": "private"},
                kind: [{"file_id": "synthetic"}]
                if kind == "photo"
                else {"file_id": "synthetic"},
            },
        }
    ]

    async def run() -> None:
        adapter = Telegram(p.org_id, {"bot_token": TOKEN})
        try:
            async for incoming in adapter.poll():
                await gateway.Gateway(engine).handle(
                    incoming, "12345", setting.credentials, adapter
                )
        finally:
            await adapter.close()

    asyncio.run(run())
    assert (
        telegram_server["requests"][-1][1]["text"] == "该入口暂不支持文件，请在网页上传"
    )


def test_http_binding_cycle(
    demo: tuple,
    db: Session,
    client: TestClient,
    telegram_server: dict,
    caplog: pytest.LogCaptureFixture,
) -> None:
    base, people, auth = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    setting = enable(db, p)
    g = gateway.Gateway(engine)
    response = client.post(base + "/me/im-bind-code", headers=auth["employee"])
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    code = response.json()["code"]
    assert len(code) == 6 and code.isdigit()
    stored = db.exec(select(ImBindCode).where(ImBindCode.org_id == p.org_id)).one()
    assert stored.code_hash != code and code not in repr(stored)
    caplog.set_level(logging.DEBUG)

    async def run() -> None:
        adapter = Telegram(p.org_id, {"bot_token": TOKEN})
        try:
            assert await adapter.test_connection() == "12345"

            async def pump(update_id: int, message: str) -> None:
                telegram_server["updates"] = [
                    {
                        "update_id": update_id,
                        "message": {
                            "from": {"id": 100, "is_bot": False},
                            "chat": {"id": 100, "type": "private"},
                            "text": message,
                        },
                    }
                ]
                async for incoming in adapter.poll():
                    await g.handle(incoming, "12345", setting.credentials, adapter)

            await pump(10, "绑定 " + code)
            await pump(10, "绑定 " + code)
            sends = [
                body
                for method, body in telegram_server["requests"]
                if method == "sendMessage"
            ]
            assert len(sends) == 1 and sends[0]["text"].startswith("绑定成功")
            rows = client.get(base + "/me/im-bindings", headers=auth["employee"]).json()
            assert (
                len(rows) == 1
                and rows[0]["active"]
                and rows[0]["external_user_id"] == "100"
            )
            assert TOKEN not in json.dumps(rows)
            await pump(11, "合成私聊正文")
            assert "先配置模型" in telegram_server["requests"][-1][1]["text"]
            assert (
                client.delete(
                    base + "/me/im-bindings/telegram", headers=auth["employee"]
                ).status_code
                == 204
            )
            await pump(12, "解绑后的合成私聊")
            assert telegram_server["requests"][-1][1]["text"] == binding.GUIDE
            assert adapter.offset == 13
            assert (
                client.get(base + "/me/im-bindings", headers=auth["employee"]).json()
                == []
            )
        finally:
            await adapter.close()

    asyncio.run(run())
    assert TOKEN not in caplog.text and "合成私聊正文" not in caplog.text
    assert "解绑后的合成私聊" not in caplog.text


def test_binding_limit_is_shared_across_accounts(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    enable(db, p)
    code = binding.create_code(db, p).code
    # A small shared threshold exercises the real limiter with distinct accounts.
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 6)
    wrong = "000000" if code != "000000" else "000001"
    for i in range(settings.LOGIN_MAX_FAILURES_PER_IP):
        user = str(100 + i % 3)
        assert not binding.bind(db, p.org_id, "telegram", user, user, "12345", wrong)
    attempts = db.exec(
        select(LoginAttempt).where(LoginAttempt.ip == f"im:{p.org_id}:telegram")
    ).all()
    assert len(attempts) == settings.LOGIN_MAX_FAILURES_PER_IP
    assert len({a.identifier_norm for a in attempts}) == 3
    with pytest.raises(LoginLimited):
        binding.bind(db, p.org_id, "telegram", "999", "999", "12345", code)
    db.rollback()
    assert binding.list_bindings(db, p) == []
    stored = db.exec(select(ImBindCode).where(ImBindCode.org_id == p.org_id)).one()
    assert stored.used_at is None


def test_gateway_polls_and_sends_through_http(
    demo: tuple, db: Session, telegram_server: dict
) -> None:
    _, people, _ = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    setting = enable(db, p)
    code = binding.create_code(db, p).code
    telegram_server["updates"] = [
        {
            "update_id": 1001,
            "message": {
                "from": {"id": 100, "is_bot": False},
                "chat": {"id": 100, "type": "private"},
                "text": "绑定 " + code,
            },
        }
    ]

    async def run() -> None:
        g = gateway.Gateway(engine)
        task = asyncio.create_task(g.connect(p.org_id, "telegram", setting.credentials))
        try:

            async def received() -> None:
                while not any(
                    method == "sendMessage" for method, _ in telegram_server["requests"]
                ):
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(received(), timeout=5)
            methods = [method for method, _ in telegram_server["requests"]]
            assert methods[:3] == ["getMe", "getWebhookInfo", "getUpdates"]
            assert binding.current_binding(
                db, p.org_id, "telegram", "100", "100", "12345"
            )
            # One blocked recipient must not stop the entire enterprise's polling.
            telegram_server["responses"]["sendMessage"] = (
                403,
                b"private-upstream-body",
            )
            telegram_server["updates"] = [
                {
                    "update_id": 1002,
                    "message": {
                        "from": {"id": 200, "is_bot": False},
                        "chat": {"id": 200, "type": "private"},
                        "text": "hello",
                    },
                }
            ]

            async def consumed() -> None:
                while not any(
                    method == "getUpdates" and body["offset"] == 1003
                    for method, body in telegram_server["requests"]
                ):
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(consumed(), timeout=5)
            assert not task.done()
            # Replacing the bot invalidates the old binding in personal settings too.
            db.refresh(setting)
            setting.bot_identity = "99999"
            db.add(setting)
            db.commit()
            assert not binding.list_bindings(db, p)[0].active
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert not g.identities

    asyncio.run(run())


def test_codes_scope_reuse_and_rate_limit(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    other = principal(db, p.org_id, people["E01"].id)
    setting = enable(db, p)
    g = gateway.Gateway(engine)
    code = binding.create_code(db, p).code
    assert (
        g.dispatch(
            event(p.org_id, "绑定 " + code, private=False), "12345", setting.credentials
        )
        == "请私聊我"
    )
    assert (
        g.dispatch(event(p.org_id, "hello"), "12345", setting.credentials)
        == binding.GUIDE
    )
    regenerated = binding.create_code(db, p).code
    assert (
        g.dispatch(event(p.org_id, "绑定 " + code), "12345", setting.credentials)
        == binding.GUIDE
    )
    assert g.dispatch(
        event(p.org_id, "绑定 " + regenerated), "12345", setting.credentials
    ).startswith("绑定成功")
    assert (
        g.dispatch(
            event(p.org_id, "绑定 " + regenerated, user="200"),
            "12345",
            setting.credentials,
        )
        == binding.GUIDE
    )
    # A valid second employee's code cannot take over an already bound account.
    second = binding.create_code(db, other).code
    assert (
        g.dispatch(event(p.org_id, "绑定 " + second), "12345", setting.credentials)
        == binding.GUIDE
    )
    assert (
        len(db.exec(select(ImBinding).where(ImBinding.org_id == p.org_id)).all()) == 1
    )
    assert binding.bind(db, p.org_id, "telegram", "200", "200", "12345", second)
    binding.unbind(db, p, "telegram")
    expired = binding.create_code(db, p).code
    row = db.exec(
        select(ImBindCode).where(
            ImBindCode.org_id == p.org_id, ImBindCode.employee_id == p.employee_id
        )
    ).one()
    row.expires_at = utc_now() - timedelta(seconds=1)
    db.add(row)
    db.commit()
    assert (
        g.dispatch(
            event(p.org_id, "绑定 " + expired, user="300"), "12345", setting.credentials
        )
        == binding.GUIDE
    )
    valid = binding.create_code(db, p).code
    for _ in range(5):
        assert (
            g.dispatch(
                event(p.org_id, "绑定 不是验证码", user="400"),
                "12345",
                setting.credentials,
            )
            == binding.GUIDE
        )
    assert (
        g.dispatch(
            event(p.org_id, "绑定 " + valid, user="400"), "12345", setting.credentials
        )
        == "当前请求较多，请稍后再试"
    )
    assert not db.exec(
        select(ImBinding).where(
            ImBinding.org_id == p.org_id, ImBinding.external_user_id == "400"
        )
    ).all()
    foreign = Organization(slug=uuid4().hex, name="Synthetic tenant")
    db.add(foreign)
    db.commit()
    try:
        foreign_setting = ImSetting(
            org_id=foreign.id,
            platform="telegram",
            enabled=True,
            credentials=setting.credentials,
            bot_identity="54321",
            updated_by_user_id=p.user_id,
        )
        # A tenant needs its own membership for the settings composite foreign key.
        db.add(OrgMembership(org_id=foreign.id, user_id=p.user_id))
        db.flush()
        db.add(foreign_setting)
        db.commit()
        assert (
            g.dispatch(
                event(foreign.id, "绑定 " + valid), "54321", foreign_setting.credentials
            )
            == binding.GUIDE
        )
    finally:
        from tests.utils.org import delete_test_organization

        delete_test_organization(db, foreign.id)


def test_fresh_code_can_renew_the_same_binding(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    enable(db, p)
    assert binding.bind(
        db, p.org_id, "telegram", "100", "100", "12345", binding.create_code(db, p).code
    )
    user = db.get(User, p.user_id)
    previous = user.password_changed_at
    try:
        user.password_changed_at = utc_now()
        db.add(user)
        db.commit()
        assert (
            binding.current_binding(db, p.org_id, "telegram", "100", "100", "12345")
            is None
        )
        fresh = binding.create_code(db, p).code
        assert binding.bind(db, p.org_id, "telegram", "100", "100", "12345", fresh)
        assert binding.current_binding(db, p.org_id, "telegram", "100", "100", "12345")
        assert not binding.bind(db, p.org_id, "telegram", "100", "100", "12345", fresh)
    finally:
        user.password_changed_at = previous
        db.add(user)
        db.commit()


@pytest.mark.parametrize(
    "change", ["inactive", "must_change", "password", "membership", "bot", "chat"]
)
def test_binding_revalidates_identity(demo: tuple, db: Session, change: str) -> None:
    _, people, _ = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    setting = enable(db, p)
    assert binding.bind(
        db, p.org_id, "telegram", "100", "100", "12345", binding.create_code(db, p).code
    )
    assert binding.current_binding(db, p.org_id, "telegram", "100", "100", "12345")
    user = db.get(User, p.user_id)
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == p.org_id, OrgMembership.user_id == p.user_id
        )
    ).one()
    old = (
        user.is_active,
        user.must_change_password,
        user.password_changed_at,
        member.employee_id,
    )
    try:
        if change == "inactive":
            user.is_active = False
        elif change == "must_change":
            user.must_change_password = True
        elif change == "password":
            user.password_changed_at = utc_now()
        elif change == "membership":
            member.employee_id = None
        db.add_all([user, member])
        db.commit()
        identity = "99999" if change == "bot" else "12345"
        incoming = event(p.org_id, "合成的本人经历")
        if change == "chat":
            incoming = Event(
                p.org_id, "telegram", uuid4().hex, "100", "999", True, "合成正文"
            )
        assert (
            gateway.Gateway(engine).dispatch(incoming, identity, setting.credentials)
            == binding.GUIDE
        )
        if change not in ("bot", "chat"):
            assert not binding.list_bindings(db, p)[0].active
    finally:
        (
            user.is_active,
            user.must_change_password,
            user.password_changed_at,
            member.employee_id,
        ) = old
        db.add_all([user, member])
        db.commit()


def test_api_tenant_and_owner_permissions(
    demo: tuple, db: Session, client: TestClient
) -> None:
    base, people, auth = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    enable(db, p)
    assert binding.bind(
        db, p.org_id, "telegram", "100", "100", "12345", binding.create_code(db, p).code
    )
    assert (
        client.post(base + "/me/im-bind-code", headers=auth["admin"]).status_code == 404
    )
    for method, suffix in [
        ("GET", "/im-bindings"),
        ("POST", "/im-bind-code"),
        ("DELETE", "/im-bindings/telegram"),
    ]:
        assert (
            client.request(
                method, base + "/me" + suffix, headers=auth["foreign"]
            ).status_code
            == 404
        )
    assert client.get(base + "/me/im-bindings", headers=auth["manager"]).json() == []
    assert (
        client.delete(
            base + "/me/im-bindings/telegram", headers=auth["manager"]
        ).status_code
        == 204
    )
    assert (
        len(client.get(base + "/me/im-bindings", headers=auth["employee"]).json()) == 1
    )


def test_migration_and_event_cleanup(
    migration_engine: Engine, demo: tuple, db: Session
) -> None:
    migrate(migration_engine, "downgrade", "b117002bc001")
    with migration_engine.connect() as connection:
        assert "im_binding" not in inspect(connection).get_table_names()
    migrate(migration_engine, "upgrade", "head")
    with migration_engine.connect() as connection:
        schema = inspect(connection)
        for name in ("im_binding", "im_bind_code"):
            assert any(
                fk["constrained_columns"] == ["org_id", "employee_id"]
                for fk in schema.get_foreign_keys(name)
            )
        assert schema.get_pk_constraint("im_event")["constrained_columns"] == [
            "org_id",
            "platform",
            "event_id",
        ]
        assert (
            connection.execute(
                text("SELECT count(*) FROM alembic_version")
            ).scalar_one()
            == 1
        )
    org_id = demo[1]["E02"].org_id
    db.add_all(
        [
            ImEvent(
                org_id=org_id,
                platform="telegram",
                event_id="old",
                received_at=utc_now() - timedelta(days=8),
            ),
            ImEvent(org_id=org_id, platform="telegram", event_id="recent"),
        ]
    )
    db.commit()
    binding.cleanup_events(db)
    assert [
        row.event_id
        for row in db.exec(select(ImEvent).where(ImEvent.org_id == org_id)).all()
    ] == ["recent"]


def test_telegram_webhook_chunks_rate_limit_and_normalization(
    telegram_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        adapter = Telegram(uuid4(), {"bot_token": TOKEN})
        try:
            telegram_server["webhook"] = "https://synthetic.example/hook"
            with pytest.raises(ImError, match="webhook_exists"):
                _ = [incoming async for incoming in adapter.poll()]
            assert not any(
                method == "getUpdates" for method, _ in telegram_server["requests"]
            )
            telegram_server["webhook"] = ""
            telegram_server["updates"] = [
                {
                    "update_id": 1,
                    "message": {
                        "from": {"id": 100, "is_bot": False},
                        "chat": {"id": -200, "type": "group"},
                        "text": "群消息",
                    },
                },
                {
                    "update_id": 2,
                    "message": {
                        "from": {"id": 100, "is_bot": False},
                        "chat": {"id": 300, "type": "private"},
                        "text": "不匹配的私聊",
                    },
                },
                {"update_id": 3},
            ]
            items = [incoming async for incoming in adapter.poll()]
            assert not items[0].private and items[0].external_chat_id == "-200"
            assert items[1].text is None and items[2].text is None
            assert adapter.offset == 4
            waits = []

            async def limited_sleep(seconds: float) -> None:
                waits.append(seconds)
                telegram_server["responses"].clear()

            monkeypatch.setattr(telegram.asyncio, "sleep", limited_sleep)
            telegram_server["responses"]["sendMessage"] = (
                429,
                b'{"parameters":{"retry_after":2}}',
            )
            await adapter.send_text("100", "合" * 6001)
            sends = [
                body["text"]
                for method, body in telegram_server["requests"]
                if method == "sendMessage"
            ]
            assert [len(message) for message in sends] == [3000, 3000, 3000, 1]
            assert waits == [2]
        finally:
            await adapter.close()
        with pytest.raises(ImError, match="network"):
            await adapter.send_text("100", "断线后的合成提醒")

    asyncio.run(run())


def test_connection_deadline_includes_platform_retry_delay(
    demo: tuple, db: Session, telegram_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    enable(db, p)
    original = asyncio.timeout
    deadlines = []

    def short_deadline(seconds: float) -> asyncio.Timeout:
        deadlines.append(seconds)
        return original(0.01)

    monkeypatch.setattr(telegram.asyncio, "timeout", short_deadline)
    telegram_server["responses"]["getMe"] = (429, b'{"parameters":{"retry_after":60}}')

    result = asyncio.run(im_settings.test_connection(db, p.org_id, "telegram"))
    assert not result.ok and result.message == "连接超时，请检查网络"
    assert deadlines == [10]


def test_supervisor_changes_and_duplicate_bot(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, people, _ = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    setting = enable(db, p)
    instances = []

    class Fake:
        def __init__(self, org_id: UUID, credentials: dict[str, str]) -> None:
            self.org_id, self.credentials, self.closed = org_id, credentials, False
            instances.append(self)

        async def test_connection(self) -> str:
            return "12345"

        async def poll(self) -> AsyncIterator[Event]:
            await asyncio.Event().wait()
            yield event(self.org_id, "unused")

        async def send_text(self, external_chat_id: str, text: str) -> None:
            raise AssertionError("No message expected")

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setitem(gateway.ADAPTERS, "telegram", Fake)

    async def run() -> None:
        g = gateway.Gateway(engine)
        try:
            await g.refresh()
            await asyncio.sleep(0)
            assert len(instances) == 1
            original = g.tasks[p.org_id, "telegram"][1]
            # Re-saving the same secret and unrelated settings must not restart polling.
            before = setting.credentials
            im_settings.save_setting(
                db,
                p,
                "telegram",
                ImSettingUpdate(
                    enabled=True,
                    data_transfer_acknowledged=True,
                    credentials={"bot_token": TOKEN},
                ),
            )
            db.refresh(setting)
            assert before == setting.credentials
            await g.refresh()
            assert g.tasks[p.org_id, "telegram"][1] is original
            setting.credentials = encrypt_secret(
                json.dumps({"bot_token": "12345:rotated"})
            )
            db.add(setting)
            db.commit()
            await g.refresh()
            await asyncio.sleep(0)
            assert instances[0].closed and len(instances) == 2
            setting.enabled = False
            db.add(setting)
            db.commit()
            assert (
                g.dispatch(event(p.org_id, "private"), "12345", setting.credentials)
                is None
            )
            await g.refresh()
            assert instances[1].closed and not g.tasks
            setting.enabled = True
            db.add(setting)
            db.commit()
            await g.refresh()
            await asyncio.sleep(0)
            # Refuse a second tenant before it receives any updates from the same bot.
            foreign = Organization(
                slug=uuid4().hex, name="Synthetic duplicate bot tenant"
            )
            db.add(foreign)
            db.flush()
            db.add(OrgMembership(org_id=foreign.id, user_id=p.user_id))
            db.flush()
            db.add(
                ImSetting(
                    org_id=foreign.id,
                    platform="telegram",
                    enabled=True,
                    credentials=setting.credentials,
                    updated_by_user_id=p.user_id,
                )
            )
            db.commit()
            try:
                await g.refresh()
                await asyncio.sleep(0)
                assert g.tasks[foreign.id, "telegram"][1].done()
                assert "bot_already_used" in caplog.text
                assert instances[-1].closed
                count = len(instances)
                await g.refresh()
                assert len(instances) == count
            finally:
                from tests.utils.org import delete_test_organization

                delete_test_organization(db, foreign.id)
        finally:
            for _, task in g.tasks.values():
                task.cancel()
            await asyncio.gather(
                *(task for _, task in g.tasks.values()), return_exceptions=True
            )
            assert not g.identities and all(instance.closed for instance in instances)

    asyncio.run(run())


def test_network_backoff_and_shutdown(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway, "dispatch_worker_alerts", lambda *_args: None)
    _, people, _ = demo
    p = principal(db, people["E02"].org_id, people["E02"].id)
    setting = enable(db, p)
    delays = []
    closed = []

    class Offline:
        def __init__(self, _org: UUID, _credentials: dict[str, str]) -> None:
            pass

        async def test_connection(self) -> str:
            raise ImError("network", retryable=True)

        async def poll(self) -> AsyncIterator[Event]:
            raise AssertionError("Offline")
            yield event(p.org_id, "unused")

        async def send_text(self, external_chat_id: str, text: str) -> None:
            raise AssertionError("Offline")

        async def close(self) -> None:
            closed.append(True)

    async def backoff(seconds: float) -> None:
        delays.append(seconds)
        if len(delays) == 8:
            raise asyncio.CancelledError()

    monkeypatch.setitem(gateway.ADAPTERS, "telegram", Offline)
    monkeypatch.setattr(gateway.asyncio, "sleep", backoff)
    g = gateway.Gateway(engine)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(g.connect(p.org_id, "telegram", setting.credentials))
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60] and len(closed) == 8
    delays.clear()

    async def stop(seconds: float) -> None:
        assert seconds == 10
        raise asyncio.CancelledError()

    monkeypatch.setattr(gateway.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(g.run())
    assert all(task.done() for _, task in g.tasks.values())


def test_poll_handles_other_people_while_preserving_sender_order(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    setting = enable(db, p)

    async def run() -> None:
        first_started, other_replied = asyncio.Event(), asyncio.Event()
        order = []
        active = 0
        peak = 0

        class Fake:
            def __init__(self, *_args: object) -> None:
                self.closed = False

            async def test_connection(self) -> str:
                return "12345"

            async def poll(self) -> AsyncIterator[Event]:
                yield replace(event(p.org_id, "first"), external_user_id="A")
                yield replace(
                    event(p.org_id, "button"),
                    external_user_id="A",
                    callback_id="button",
                )
                for i in range(8):
                    yield replace(event(p.org_id, str(i)), external_user_id=str(i))
                await asyncio.Event().wait()

            async def close(self) -> None:
                assert active == 0
                self.closed = True

        async def handle(incoming: Event, *_args: object) -> None:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                order.append(incoming.text)
                if incoming.text == "first":
                    first_started.set()
                    await asyncio.wait_for(other_replied.wait(), 1)
                elif incoming.callback_id:
                    assert other_replied.is_set()
                else:
                    await first_started.wait()
                    other_replied.set()
                    await asyncio.sleep(0.01)
            finally:
                active -= 1

        g = gateway.Gateway(engine)
        monkeypatch.setitem(gateway.ADAPTERS, "telegram", Fake)
        monkeypatch.setattr(g, "handle", handle)
        connection = asyncio.create_task(
            g.connect(p.org_id, "telegram", setting.credentials)
        )
        try:
            await asyncio.wait_for(other_replied.wait(), 2)
            while len(order) < 10:
                await asyncio.sleep(0)
            assert order.index("first") < order.index("button")
            assert 2 <= peak <= 4
        finally:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
            assert active == 0

    asyncio.run(run())


@pytest.mark.parametrize(
    ("source", "code", "retryable"),
    [
        ("handle", "recipient_unavailable", True),
        ("handle", "timeout", True),
        ("handle", "invalid_response", False),
        ("poll", "network", True),
        ("poll", "invalid_credentials", False),
    ],
)
def test_concurrent_poll_errors_and_cancellation(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: str,
    code: str,
    retryable: bool,
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    setting = enable(db, p)

    async def run() -> None:
        instances = []
        idle_started, idle_stopped, finished = (asyncio.Event() for _ in range(3))

        class Fake:
            def __init__(self, *_args: object) -> None:
                self.number = len(instances)
                instances.append(self)

            async def test_connection(self) -> str:
                if source == "poll" and retryable and self.number:
                    finished.set()
                return "12345"

            async def poll(self) -> AsyncIterator[Event]:
                if self.number == 0:
                    yield replace(event(p.org_id, "idle"), external_user_id="A")
                    if source == "poll":
                        await idle_started.wait()
                        raise ImError(code, retryable=retryable)
                    yield replace(event(p.org_id, "error"), external_user_id="B")
                    yield replace(event(p.org_id, "after"), external_user_id="C")
                await asyncio.Event().wait()

            async def close(self) -> None:
                if source == "poll":
                    assert idle_stopped.is_set()

        async def handle(incoming: Event, *_args: object) -> None:
            if incoming.text == "idle":
                idle_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    idle_stopped.set()
            elif incoming.text == "error":
                await idle_started.wait()
                raise ImError(code, retryable=retryable)
            else:
                if source == "handle":
                    finished.set()

        async def backoff(_seconds: float) -> None:
            assert idle_stopped.is_set()

        monkeypatch.setitem(gateway.ADAPTERS, "telegram", Fake)
        monkeypatch.setattr(gateway.asyncio, "sleep", backoff)
        g = gateway.Gateway(engine)
        monkeypatch.setattr(g, "handle", handle)
        connection = asyncio.create_task(
            g.connect(p.org_id, "telegram", setting.credentials)
        )
        try:
            if source == "poll" and not retryable:
                await asyncio.wait_for(connection, 2)
                assert len(instances) == 1
                assert idle_stopped.is_set()
                assert f"code={code}" in caplog.text
            else:
                await asyncio.wait_for(finished.wait(), 2)
                assert len(instances) == (2 if source == "poll" else 1)
                assert not connection.done()
                if source == "handle":
                    assert not idle_stopped.is_set()
                    assert f"code={code}" in caplog.text
        finally:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
            assert idle_stopped.is_set()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("failure_stage", "code", "retryable"),
    [
        ("render", "invalid_response", False),
        ("render", "rate_limited", True),
        ("clear_buttons", "timeout", True),
        ("send_text", "unavailable", True),
    ],
)
def test_poll_isolates_single_message_im_errors_with_concurrent_and_followup_users(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_stage: str,
    code: str,
    retryable: bool,
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    setting = enable(db, p)
    assert binding.bind(
        db,
        p.org_id,
        "telegram",
        "A",
        "chat-A",
        "12345",
        binding.create_code(db, p).code,
    )
    g = gateway.Gateway(engine)
    session_a = actions.conversation(
        db,
        p,
        replace(
            event(p.org_id, "seed"), external_user_id="A", external_chat_id="chat-A"
        ),
        "12345",
    )
    reply_a_fail = actions.Reply(
        session_a.id,
        bot_s.TurnResponse(messages=[bot_s.TextMessage(text="unused-a")]),
        clear_buttons=(failure_stage == "clear_buttons"),
    )
    db.commit()

    def dispatch(incoming: Event, *_args: object) -> actions.Reply | str:
        if incoming.external_user_id == "A" and incoming.text == "a-fail":
            return "str-reply-a" if failure_stage == "send_text" else reply_a_fail
        if incoming.external_user_id == "A":
            return "a-followup-ok"
        return "b-concurrent-ok"

    monkeypatch.setattr(g, "dispatch", dispatch)

    async def run() -> None:
        a_failed = asyncio.Event()
        all_delivered = asyncio.Event()
        delivered: list[tuple[str, str]] = []
        sent_count = 0

        class Fake:
            async def poll(self) -> AsyncIterator[Event]:
                yield replace(
                    event(p.org_id, "a-fail"),
                    external_user_id="A",
                    external_chat_id="chat-A",
                    message_id="msg-1",
                )
                yield replace(
                    event(p.org_id, "b-msg"),
                    external_user_id="B",
                    external_chat_id="chat-B",
                )
                yield replace(
                    event(p.org_id, "a-ok"),
                    external_user_id="A",
                    external_chat_id="chat-A",
                )
                await asyncio.Event().wait()

            async def clear_buttons(self, _chat: str, _message_id: str) -> None:
                if failure_stage == "clear_buttons":
                    a_failed.set()
                    raise ImError(code, retryable=retryable)

            async def render(self, chat_id: str, body: str, _buttons: list) -> str:
                if chat_id == "chat-A" and failure_stage == "render":
                    a_failed.set()
                    raise ImError(code, retryable=retryable)
                delivered.append((chat_id, body))
                return "m-render"

            async def send_text(self, chat_id: str, text: str) -> None:
                nonlocal sent_count
                if chat_id == "chat-A" and text == "str-reply-a":
                    a_failed.set()
                    raise ImError(code, retryable=retryable)
                if chat_id == "chat-B":
                    await asyncio.wait_for(a_failed.wait(), 1)
                delivered.append((chat_id, text))
                sent_count += 1
                if sent_count == 2:
                    all_delivered.set()

        task = asyncio.create_task(g.poll(Fake(), "12345", setting.credentials))
        waiter = asyncio.create_task(all_delivered.wait())
        try:
            done, _ = await asyncio.wait(
                [task, waiter], timeout=2, return_when=asyncio.FIRST_COMPLETED
            )
            assert waiter in done and not task.done()
            assert ("chat-B", "b-concurrent-ok") in delivered
            assert ("chat-A", "a-followup-ok") in delivered
        finally:
            task.cancel()
            waiter.cancel()
            await asyncio.gather(task, waiter, return_exceptions=True)

    asyncio.run(run())
    assert f"org={p.org_id} platform=telegram code={code}" in caplog.text
    assert TOKEN not in caplog.text
    assert "a-fail" not in caplog.text


@pytest.mark.parametrize("status", [404, 409, 500])
def test_delivery_failure_keeps_polling(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    setting = enable(db, p)
    credentials = setting.credentials
    assert binding.bind(
        db, p.org_id, "telegram", "100", "100", "12345", binding.create_code(db, p).code
    )
    g = gateway.Gateway(engine)
    first, second = event(p.org_id, "first"), event(p.org_id, "second")
    reply = actions.Reply(
        uuid4(), bot_s.TurnResponse(messages=[bot_s.TextMessage(text="unsent")])
    )

    def dispatch(incoming: Event, *_args: object) -> actions.Reply | str:
        return reply if incoming == first else "next response"

    monkeypatch.setattr(g, "dispatch", dispatch)
    if status != 404:

        def fail(*_args: object) -> None:
            raise HTTPException(status, "synthetic private detail")

        monkeypatch.setattr(store, "get_session", fail)

    async def run() -> None:
        sent = []
        finished = asyncio.Event()

        class Fake:
            async def poll(self) -> AsyncIterator[Event]:
                yield first
                yield second
                await asyncio.Event().wait()

            async def send_text(self, _chat: str, text: str) -> None:
                sent.append(text)
                if text == "next response":
                    finished.set()

        task = asyncio.create_task(g.poll(Fake(), "12345", credentials))
        waiter = asyncio.create_task(finished.wait())
        try:
            done, _ = await asyncio.wait(
                [task, waiter], timeout=1, return_when=asyncio.FIRST_COMPLETED
            )
            assert waiter in done and not task.done()
            assert sent == ["操作未完成，请重新查看后再试。", "next response"]
        finally:
            task.cancel()
            waiter.cancel()
            await asyncio.gather(task, waiter, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure", ["runtime", "key", "value", "credentials", "invalid_json"]
)
@pytest.mark.parametrize("async_startup", [False, True])
def test_refresh_restarts_crashed_task_with_backoff(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
    async_startup: bool,
) -> None:
    original_sleep = asyncio.sleep
    g = gateway.Gateway(engine)
    org_id = uuid4()
    key = (org_id, "telegram")
    credentials = encrypt_secret(
        "invalid json"
        if failure == "invalid_json"
        else json.dumps({"bot_token": TOKEN})
    )
    wanted = {key: credentials}
    instances, delays = [], []
    errors = {
        "runtime": RuntimeError("synthetic private detail"),
        "key": KeyError("synthetic private detail"),
        "value": ValueError("synthetic private detail"),
        "credentials": ImError("credentials", retryable=False),
    }

    async def run() -> None:
        delivered = asyncio.Event()

        class Fake:
            def __init__(self, *_args: object) -> None:
                self.number = len(instances)
                self.closed = False
                instances.append(self)

            async def test_connection(self) -> str:
                return "12345"

            async def poll(self) -> AsyncIterator[Event]:
                if failure in ("runtime", "key", "value") and self.number < 2:
                    if async_startup:
                        await original_sleep(0)
                    raise errors[failure]
                if failure == "credentials" and self.number == 0:
                    if async_startup:
                        await original_sleep(0)
                    raise errors[failure]
                yield event(org_id, "next message")
                await asyncio.Event().wait()

            async def send_text(self, _chat: str, text: str) -> None:
                assert text == "next response"
                delivered.set()

            async def close(self) -> None:
                self.closed = True

        monkeypatch.setitem(gateway.ADAPTERS, "telegram", Fake)
        try:
            await g.refresh()
            original = g.tasks[key][1]
            await asyncio.wait_for(
                asyncio.gather(original, return_exceptions=True), timeout=1
            )
            await g.refresh()
            if failure in ("credentials", "invalid_json"):
                assert g.tasks[key][1] is original
                assert not delays
                assert len(instances) == (1 if failure == "credentials" else 0)
                wanted[key] = encrypt_secret(json.dumps({"bot_token": "12345:rotated"}))
                await g.refresh()
                assert g.tasks[key][1] is not original
                await asyncio.wait_for(delivered.wait(), timeout=1)
                assert not g.tasks[key][1].done() and not delays
                return
            restarted = g.tasks[key][1]
            assert restarted is not original
            await asyncio.wait_for(
                asyncio.gather(restarted, return_exceptions=True), timeout=1
            )
            await g.refresh()
            newest = g.tasks[key][1]
            assert newest is not restarted
            await asyncio.wait_for(delivered.wait(), timeout=1)
            assert not newest.done()
            assert delays == [1, 2]
            assert len(instances) == 3 and all(i.closed for i in instances[:2])
            assert f"error={type(errors[failure]).__name__}" in caplog.text
            assert "IM connection crashed" in caplog.text
            assert "invalid_credentials" not in caplog.text
        finally:
            for _, task in g.tasks.values():
                task.cancel()
            await asyncio.gather(
                *(task for _, task in g.tasks.values()), return_exceptions=True
            )
            assert not g.identities and all(i.closed for i in instances)

    async def backoff(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(g, "wanted", lambda: wanted)
    monkeypatch.setattr(g, "connection_state", lambda *_args: True)
    monkeypatch.setattr(g, "enabled", lambda *_args: True)
    monkeypatch.setattr(g, "dispatch", lambda *_args: "next response")
    monkeypatch.setattr(gateway.asyncio, "sleep", backoff)
    asyncio.run(run())
    assert "synthetic private detail" not in caplog.text


def test_refresh_resets_backoff_after_connect_enters_poll_and_logs_cancelled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    g = gateway.Gateway(engine)
    org_id = uuid4()
    key = (org_id, "telegram")
    credentials = encrypt_secret(json.dumps({"bot_token": TOKEN}))
    wanted = {key: credentials}
    delays: list[float] = []
    attempts = 0

    async def run() -> None:
        class Fake:
            def __init__(self, *_args: object) -> None:
                nonlocal attempts
                self.attempt = attempts
                attempts += 1

            async def test_connection(self) -> str:
                if self.attempt < 2:
                    raise RuntimeError("synthetic connect secret")
                return "12345"

            async def poll(self) -> AsyncIterator[Event]:
                if self.attempt == 2:
                    assert g.restart_delays[key] == 4
                    yield event(org_id, "healthy")
                    assert key not in g.restart_delays
                    raise RuntimeError("synthetic poll secret")
                if self.attempt == 3:
                    raise asyncio.CancelledError()
                await asyncio.Event().wait()
                yield event(org_id, "unused")

            async def close(self) -> None:
                return None

        monkeypatch.setitem(gateway.ADAPTERS, "telegram", Fake)
        try:
            await g.refresh()
            await asyncio.gather(g.tasks[key][1], return_exceptions=True)
            await g.refresh()
            assert g.restart_delays[key] == 2
            await asyncio.gather(g.tasks[key][1], return_exceptions=True)
            await g.refresh()
            assert g.restart_delays[key] == 4
            # Attempt 2 reaches poll(), clearing restart_delays, then crashes.
            await asyncio.gather(g.tasks[key][1], return_exceptions=True)
            assert key not in g.restart_delays
            await g.refresh()
            assert g.restart_delays[key] == 2
            # Attempt 3 cancels out of poll() and logs CancelledError without leaking details.
            await asyncio.gather(g.tasks[key][1], return_exceptions=True)
            await g.refresh()
            assert delays == [1, 2, 1]
            assert g.restart_delays[key] == 4
            assert "retry_in=1 error=RuntimeError" in caplog.text
            assert "retry_in=2 error=CancelledError" in caplog.text
        finally:
            for _, task in g.tasks.values():
                task.cancel()
            await asyncio.gather(
                *(task for _, task in g.tasks.values()), return_exceptions=True
            )

    async def backoff(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(g, "wanted", lambda: wanted)
    monkeypatch.setattr(g, "connection_state", lambda *_args: True)
    monkeypatch.setattr(g, "enabled", lambda *_args: False)
    monkeypatch.setattr(g, "dispatch", lambda *_args: None)
    monkeypatch.setattr(gateway.asyncio, "sleep", backoff)
    asyncio.run(run())
    assert "synthetic connect secret" not in caplog.text
    assert "synthetic poll secret" not in caplog.text


def test_feishu_idle_resets_backoff(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from queue import Empty
    from types import SimpleNamespace

    g = gateway.Gateway(engine)
    org_id = uuid4()
    key = (org_id, "feishu")
    credentials = encrypt_secret("{}")
    g.restart_delays[key] = 4
    monkeypatch.setattr(g, "wanted", lambda: {key: credentials})
    monkeypatch.setattr(g, "connection_state", lambda *_args: True)
    delays: list[float] = []
    orig_sleep = asyncio.sleep

    async def backoff(seconds: float) -> None:
        if seconds < 1:
            await orig_sleep(0)
            return
        delays.append(seconds)

    async def run() -> None:
        idle = asyncio.Event()
        crash = False

        def empty_queue() -> tuple[str, object]:
            idle.set()
            if crash:
                raise RuntimeError("synthetic-feishu-crash")
            raise Empty

        class Idle(gateway.Feishu):
            def __init__(self, *_args: object) -> None:
                self.process = SimpleNamespace(is_alive=lambda: True)
                self.events = SimpleNamespace(get_nowait=empty_queue)

            async def test_connection(self) -> str:
                return "synthetic"

            async def close(self) -> None:
                return None

        monkeypatch.setitem(gateway.ADAPTERS, "feishu", Idle)
        monkeypatch.setattr(gateway.asyncio, "sleep", backoff)
        await g.refresh()
        task = g.tasks[key][1]
        try:
            await asyncio.wait_for(idle.wait(), 1)
            assert not task.done() and key not in g.restart_delays
            crash = True
            await asyncio.wait_for(
                asyncio.gather(task, return_exceptions=True), timeout=1
            )
            await g.refresh()
            assert g.restart_delays[key] == 2
            assert "retry_in=1 error=RuntimeError" in caplog.text
        finally:
            for _, running in g.tasks.values():
                running.cancel()
            await asyncio.gather(
                *(running for _, running in g.tasks.values()), return_exceptions=True
            )

    asyncio.run(run())
    assert "synthetic-feishu-crash" not in caplog.text
