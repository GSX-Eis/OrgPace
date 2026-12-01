import json
import logging
from typing import Any

import httpx
import pytest
import sentry_sdk
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlmodel import Session, select

from app.core.observability import before_breadcrumb
from app.core.secrets import decrypt_secret
from app.domains.audit.models import AuditEvent
from app.domains.im.models import ImSetting
from tests.utils.migrations import migrate

CREDS = {
    "feishu": {"app_id": "synthetic-app", "app_secret": "synthetic-app-secret"},
    "wecom": {
        "bot_id": "synthetic-bot",
        "secret": "synthetic-wecom-secret",
        "corp_id": "synthetic-corp",
        "contact_secret": "synthetic-contact-secret",
    },
    "telegram": {"bot_token": "12345:synthetic-token"},
    "slack": {
        "app_token": "xapp-1-synthetic-app",
        "bot_token": "xoxb-synthetic-bot",
    },
}


def test_settings(
    demo: tuple, client: TestClient, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    base, people, auth = demo
    url = base + "/im-settings"
    caplog.set_level(logging.DEBUG)
    defaults = client.get(url, headers=auth["admin"]).json()
    assert len(defaults) == 4 and all(not row["enabled"] for row in defaults)
    for platform, credentials in CREDS.items():
        body = {
            "enabled": True,
            "credentials": credentials,
            "data_transfer_acknowledged": True,
        }
        response = client.put(f"{url}/{platform}", headers=auth["admin"], json=body)
        assert response.status_code == 200, response.text
        assert response.json()["has_credentials"] and response.json()["updated_at"]
        row = db.get(ImSetting, (people["E02"].org_id, platform))
        assert row and row.credentials
        assert json.loads(decrypt_secret(row.credentials)) == credentials
        assert row.email_auto_bind == (platform != "telegram")
        old = row.credentials
        assert (
            client.put(
                f"{url}/{platform}",
                headers=auth["admin"],
                json={
                    "enabled": False,
                    "email_auto_bind": False,
                    "credentials": dict.fromkeys(credentials, ""),
                },
            ).status_code
            == 200
        )
        db.refresh(row)
        assert not row.enabled and not row.email_auto_bind and row.credentials == old
        assert (
            client.put(
                f"{url}/{platform}", headers=auth["admin"], json={"enabled": True}
            ).status_code
            == 422
        )
        assert (
            client.put(
                f"{url}/{platform}",
                headers=auth["admin"],
                json={"enabled": True, "data_transfer_acknowledged": True},
            ).status_code
            == 200
        )
        audits = db.exec(
            select(AuditEvent).where(
                AuditEvent.org_id == row.org_id,
                AuditEvent.action == "im_settings.updated",
            )
        ).all()
        assert any(set(credentials) <= set(a.details["fields"]) for a in audits)
        outputs = (
            response.text
            + client.get(url, headers=auth["admin"]).text
            + repr(audits)
            + caplog.text
            + row.credentials
        )
        assert all(secret not in outputs for secret in credentials.values())
    response = client.put(
        url + "/feishu",
        headers=auth["admin"],
        json={"credentials": {"app_secret": "updated-secret"}},
    )
    assert response.status_code == 200
    row = db.get(ImSetting, (people["E02"].org_id, "feishu"))
    db.refresh(row)
    assert json.loads(decrypt_secret(row.credentials)) == {
        **CREDS["feishu"],
        "app_secret": "updated-secret",
    }


@pytest.mark.parametrize("platform", ["telegram", "wecom", "slack"])
def test_permissions(shared_demo: tuple, client: TestClient, platform: str) -> None:
    base, _, auth = shared_demo
    for role, status in [("manager", 403), ("employee", 403), ("foreign", 404)]:
        for method, suffix, body in [
            ("GET", "", None),
            ("PUT", f"/{platform}", {"credentials": CREDS[platform]}),
            ("POST", f"/{platform}/test", None),
        ]:
            assert (
                client.request(
                    method,
                    base + "/im-settings" + suffix,
                    headers=auth[role],
                    json=body,
                ).status_code
                == status
            )


def test_validation(shared_demo: tuple, client: TestClient) -> None:
    base, _, auth = shared_demo
    for body in [
        {"enabled": True, "data_transfer_acknowledged": True},
        {"credentials": {"app_secret": "private-value"}},
        {"credentials": {"bot_token": ["private-value"]}},
        {"credentials": {"bot_token": "private-value"}},
        {"credentials": {"bot_token": "123:x/getMe?leak"}},
        {"credentials": {"bot_token": "x" * 4097}},
    ]:
        response = client.put(
            base + "/im-settings/telegram", headers=auth["admin"], json=body
        )
        assert response.status_code == 422
        assert "private-value" not in response.text
    for body in [
        {"enabled": True, "data_transfer_acknowledged": True},
        {"credentials": {"app_token": "xapp-1-private-value"}},
        {"credentials": {"app_token": "xoxb-123", "bot_token": "xoxb-private-value"}},
        {"credentials": {"app_token": "xapp-123\n", "bot_token": "xoxb-private-value"}},
        {"credentials": {"app_token": "xapp-1 2", "bot_token": "xoxb-private-value"}},
        {"credentials": {"app_token": "xapp-private-value", "bot_token": "xapp-123"}},
        {
            "enabled": True,
            "credentials": CREDS["slack"],
            "data_transfer_acknowledged": False,
        },
    ]:
        resp = client.put(base + "/im-settings/slack", headers=auth["admin"], json=body)
        assert resp.status_code == 422 and "private-value" not in resp.text


def test_connection(
    demo: tuple,
    client: TestClient,
    db: Session,
    telegram_server: dict,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    base, people, auth = demo
    url = base + "/im-settings/telegram"
    caplog.set_level(logging.DEBUG)
    assert (
        client.post(url + "/test", headers=auth["admin"]).json()["message"]
        == "请先保存应用凭据"
    )
    assert (
        client.put(
            url, headers=auth["admin"], json={"credentials": CREDS["telegram"]}
        ).status_code
        == 200
    )
    with sentry_sdk.init(
        dsn="", default_integrations=True, before_breadcrumb=before_breadcrumb
    ):

        def unexpected_release() -> None:
            pytest.fail("Telegram requests must not auto-detect a Sentry release")

        monkeypatch.setattr("sentry_sdk.client.get_default_release", unexpected_release)
        with sentry_sdk.isolation_scope() as scope:
            assert client.post(url + "/test", headers=auth["admin"]).json() == {
                "ok": True,
                "message": "连接成功",
            }
            assert "synthetic-token" not in json.dumps(scope._breadcrumbs, default=str)
    assert telegram_server["paths"] == ["/bot12345:synthetic-token/getMe"]
    for status, body, message in [
        (401, b"private-upstream-body", "应用凭据无效或没有权限"),
        (500, b"private-upstream-body", "平台服务暂时不可用"),
        (302, b"private-upstream-body", "平台服务暂时不可用"),
        (200, b"private-upstream-body", "平台返回无效响应"),
        (
            200,
            b'{"ok": false, "description": "private-upstream-body"}',
            "平台返回无效响应",
        ),
    ]:
        telegram_server.update(status=status, body=body)
        response = client.post(url + "/test", headers=auth["admin"])
        assert response.json() == {"ok": False, "message": message}
        assert "private-upstream-body" not in response.text + caplog.text
    for error, message in [
        (httpx.TimeoutException, "连接超时，请检查网络"),
        (httpx.ConnectError, "无法连接平台，请检查网络"),
    ]:

        async def fail(
            *_args: object, _error: type[Exception] = error, **_kwargs: object
        ) -> None:
            raise _error("private-upstream-body")

        with monkeypatch.context() as patch:
            patch.setattr(httpx.AsyncClient, "request", fail)
            assert (
                client.post(url + "/test", headers=auth["admin"]).json()["message"]
                == message
            )
    row = db.get(ImSetting, (people["E02"].org_id, "telegram"))
    row.credentials = "invalid-ciphertext"
    db.add(row)
    db.commit()
    assert (
        client.post(url + "/test", headers=auth["admin"]).json()["message"]
        == "保存的密钥已失效，请重新填写"
    )
    assert (
        "synthetic-token" not in caplog.text
        and "private-upstream-body" not in caplog.text
    )
    for platform in ("feishu", "wecom", "slack"):
        assert not client.post(
            base + f"/im-settings/{platform}/test", headers=auth["admin"]
        ).json()["ok"]


def test_slack_connection_route(
    demo: tuple, client: TestClient, slack_server: dict, caplog: Any
) -> None:
    base, _, auth = demo
    url = base + "/im-settings/slack"
    caplog.set_level(logging.DEBUG)
    r = client.put(url, headers=auth["admin"], json={"credentials": CREDS["slack"]})
    assert r.status_code == 200
    res = client.post(url + "/test", headers=auth["admin"]).json()
    assert res == {"ok": True, "message": "连接成功"}
    slack_server["responses"]["auth.test"] = (401, b"private-upstream-body")
    failed = client.post(url + "/test", headers=auth["admin"]).json()
    assert failed == {"ok": False, "message": "应用凭据无效或没有权限"}
    assert "private-upstream-body" not in json.dumps(failed) + caplog.text
    assert all(s not in caplog.text for s in CREDS["slack"].values())


def test_migration(migration_engine: Engine) -> None:
    from uuid import uuid4

    from app.domains.base import utc_now

    oid, uid, eid, iid, sid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    ps = {"o": oid, "u": uid, "e": eid, "i": iid, "s": sid, "t": utc_now()}
    sqls = [
        '"user" (id,username,email,hashed_password,is_active,is_superuser,'
        "must_change_password) VALUES (:u,'m','m@s.ex','x',true,false,false)",
        "organization (id,slug,name,created_at) VALUES (:o,'ms','M',:t)",
        "employee (id,org_id,display_name,created_at,updated_at,employment_status) "
        "VALUES (:e,:o,'E',:t,:t,'active')",
        "org_membership (id,org_id,user_id,employee_id,created_at) "
        "VALUES (:u,:o,:u,:e,:t)",
        "inbox_item (id,org_id,recipient_employee_id,kind,message,created_at) "
        "VALUES (:i,:o,:e,'question','m',:t)",
        "bot_session (id,org_id,employee_id,channel,started_at,last_activity_at,"
        "turn_count,request_ids) VALUES (:s,:o,:e,'slack',:t,:t,0,'{}')",
        "im_setting (org_id,platform,enabled,email_auto_bind,updated_by_user_id,"
        "updated_at) VALUES (:o,'slack',true,true,:u,:t)",
        "im_binding (id,org_id,employee_id,platform,external_user_id,"
        "external_chat_id,bot_identity,bound_via,notify,created_at) "
        "VALUES (:e,:o,:e,'slack','U1','D1','T:B','code',true,:t)",
        "im_notification (id,org_id,inbox_item_id,employee_id,platform,status,"
        "attempts,created_at) VALUES (:e,:o,:i,:e,'slack','pending',0,:t)",
        "im_event (org_id,platform,event_id,received_at) VALUES (:o,'slack','Ev1',:t)",
        "im_action (token,org_id,platform,bot_identity,employee_id,session_id,"
        "external_chat_id,message_id,action,expires_at) "
        "VALUES ('t1',:o,'slack','T:B',:e,:s,'D1','1.1','{}'::jsonb,:t)",
    ]
    with migration_engine.begin() as conn:
        for q in sqls:
            conn.execute(text(f"INSERT INTO {q}"), ps)
    migrate(migration_engine, "downgrade", "e58a1b2c3d4f")
    with migration_engine.connect() as conn:
        for sql in (
            "SELECT count(*) FROM im_setting WHERE platform = 'slack'",
            "SELECT count(*) FROM bot_session WHERE channel = 'slack'",
        ):
            assert conn.execute(text(sql)).scalar_one() == 0
    migrate(migration_engine, "downgrade", "a98e001bc001")
    with migration_engine.connect() as connection:
        assert "im_setting" not in inspect(connection).get_table_names()
    migrate(migration_engine, "upgrade", "head")
    with migration_engine.connect() as connection:
        assert inspect(connection).get_pk_constraint("im_setting")[
            "constrained_columns"
        ] == ["org_id", "platform"]
        assert (
            connection.execute(
                text("SELECT count(*) FROM alembic_version")
            ).scalar_one()
            == 1
        )
        assert any(
            fk["constrained_columns"] == ["org_id", "updated_by_user_id"]
            for fk in inspect(connection).get_foreign_keys("im_setting")
        )


@pytest.mark.parametrize("platform", ["feishu", "wecom", "telegram", "slack"])
def test_omitted_auto_bind_preserves_setting(
    demo: tuple, client: TestClient, platform: str
) -> None:
    base, _, auth = demo
    url = f"{base}/im-settings/{platform}"
    assert (
        client.put(url, headers=auth["admin"], json={"email_auto_bind": False}).json()[
            "email_auto_bind"
        ]
        is False
    )
    response = client.put(url, headers=auth["admin"], json={"enabled": False})
    assert response.status_code == 200
    assert response.json()["email_auto_bind"] is False
    explicit = client.put(url, headers=auth["admin"], json={"email_auto_bind": True})
    assert explicit.status_code == 200
    assert explicit.json()["email_auto_bind"] == (platform != "telegram")
