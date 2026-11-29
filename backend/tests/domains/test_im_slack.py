import asyncio
import json
import logging
from base64 import b64decode
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sentry_sdk
from pydantic import SecretStr
from sqlmodel import Session, col, delete, select
from websockets.exceptions import WebSocketException

from app.core.db import engine
from app.core.observability import before_breadcrumb
from app.core.secrets import decrypt_secret, encrypt_secret
from app.domains.bot import core, store
from app.domains.bot.models import BotAttachment, BotSession
from app.domains.change_request.models import ProfileChangeRequest
from app.domains.chat_runtime import attachments
from app.domains.im import actions, binding, gateway
from app.domains.im.adapters import slack
from app.domains.im.adapters.base import Event, ImError
from app.domains.im.models import (
    ImAction,
    ImBindCode,
    ImBinding,
    ImNotification,
    ImSetting,
)
from app.domains.im.schemas import ImSettingUpdate
from app.domains.im.settings import save_setting
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.inbox.service import add_item
from app.domains.org.models import Employee, EmploymentStatus, Organization
from tests.api.routes.test_employee_requests import payload
from tests.domains.test_bot_core import enable as enable_model
from tests.domains.test_im_gateway import principal

pytestmark = pytest.mark.usefixtures("reset_login_attempts")
CREDS = {"app_token": "xapp-1-synth-app", "bot_token": "xoxb-synth-bot"}
ID = "T_SYNTH:B_SYNTH"
AUTH, BOT, OPEN = "auth.test", "bots.info", "apps.connections.open"
LONG_ERR = "内容较长，请在网页查看完整内容并操作。"
FILE_ERR = "无法读取文件，请稍后重试"
PERM_ERR = "无法读取文件，请让管理员在 Slack 应用中开通文件权限"
SIZE_ERR = "文件超出限制：图片不超过 5 MB，文件不超过 10 MB"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def _err(code: str) -> bytes:
    return json.dumps({"ok": False, "error": code}).encode()


def _ev(env: str, eid: str, txt: str | None = "hi", **kw: Any) -> dict[str, Any]:
    ch, ct = kw.pop("ch", "D100"), kw.pop("ct", "im")
    aid, tm = kw.pop("aid", "A_SYNTH"), kw.pop("team", "T_SYNTH")
    auths = kw.pop("auths", None)
    ev: dict[str, Any] = {"type": "message", "user": "U100", "channel": ch}
    ev["channel_type"] = ct
    if txt is not None:
        ev["text"] = txt
    ev.update(kw)
    pl: dict[str, Any] = {"event_id": eid, "api_app_id": aid, "team_id": tm}
    pl["event"] = ev
    if auths:
        pl["authorizations"] = auths
    return {"type": "events_api", "envelope_id": env, "payload": pl}


def _act(env: str, ch: str, ts: str | None, tok: str, ats: str, **kw: Any) -> dict:
    aid, tm = kw.pop("aid", "A_SYNTH"), kw.pop("team", "T_SYNTH")
    pl: dict[str, Any] = {"type": "block_actions", "api_app_id": aid}
    pl["team"], pl["user"] = {"id": tm}, {"id": "U100"}
    pl["channel"], pl["message"] = {"id": ch}, {"ts": ts}
    pl["actions"] = [{"value": tok, "action_ts": ats}]
    return {"type": "interactive", "envelope_id": env, "payload": pl}


def test_connection_render_and_redaction(
    slack_server: dict, monkeypatch: Any, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    s, req, resp = slack_server, slack_server["requests"], slack_server["responses"]

    async def run() -> None:
        ad = slack.Slack(uuid4(), CREDS)
        try:
            sentry_sdk.init(dsn="", before_breadcrumb=before_breadcrumb)
            with sentry_sdk.isolation_scope() as sc:
                assert await ad.test_connection() == ID
                assert (ad.app_id, ad.bot_user_id) == ("A_SYNTH", "U_BOT")
                assert ad.socket is None
                crumbs = json.dumps(sc._breadcrumbs, default=str)
                assert all(v not in crumbs for v in (*CREDS.values(), s["wss_url"]))
            ent = b'{"ok":true,"team_id":"T","bot_id":"B","user_id":"U","is_enterprise_install":true}'
            del_b = b'{"ok":true,"bot":{"id":"B1","deleted":true}}'
            bad_u = b'{"ok":true,"url":"http://bad"}'
            cases = [
                (AUTH, 401, b"priv", "credentials", False),
                (AUTH, 200, ent, "credentials", False),
                (BOT, 200, _err("missing_scope"), "credentials", False),
                (BOT, 200, del_b, "credentials", False),
                (OPEN, 200, _err("missing_scope"), "credentials", False),
                (OPEN, 200, bad_u, "invalid_response", True),
                (AUTH, 429, b"rl", "rate_limited", True),
                (AUTH, 200, _err("ratelimited"), "rate_limited", True),
                (AUTH, 503, b"503", "unavailable", True),
                (AUTH, 200, b"bad", "invalid_response", True),
            ]

            async def chk(code: str, rf: bool) -> None:
                with pytest.raises(ImError) as e:
                    await ad.test_connection()
                assert (e.value.code, e.value.retryable) == (code, rf)
                assert all(x not in str(e.value) for x in ("priv", "xapp-leak"))

            for m, st, raw, code, rf in cases:
                resp.clear()
                resp[m] = (st, raw)
                await chk(code, rf)
            resp.clear()
            s["ws_app_id"] = "A_OTHER"
            await chk("credentials", False)
            s["ws_app_id"], s["hello"] = "A_SYNTH", {"type": "hello"}
            await chk("invalid_response", True)
            s["hello"] = None
            for cls, code in (
                (httpx.TimeoutException, "timeout"),
                (httpx.ConnectError, "network"),
            ):

                async def fail(*_a: object, _c: type = cls, **_k: object) -> None:
                    raise _c("xapp-leak")

                with monkeypatch.context() as mp:
                    mp.setattr(ad.client, "request", fail)
                    await chk(code, True)
            await ad.send_text("D123", "a" * 3005)
            lens = [len(b["text"]) for m, b in req if m == "chat.postMessage"]
            assert lens == [3000, 5]
            ts = await ad.render(
                "D123",
                "请确认 *请求*",
                [("确认", "t1")],
                links=[("网", "https://ex.invalid")],
            )
            c = req[-1][1]
            assert ts.startswith("1700000000.")
            assert c["blocks"][0]["text"]["type"] == "plain_text"
            assert c["blocks"][1]["elements"][0]["value"] == "t1"
            assert c["blocks"][2]["elements"][0]["url"] == "https://ex.invalid"
            for txt, ls in (
                ("长" * 3001, None),
                ("x" * 2900, [("w", "https://ex.invalid/" + "a" * 8000)]),
            ):
                await ad.render("D123", txt, [("c", "t")], links=ls)
                assert req[-1][1]["text"] == LONG_ERR
                assert len(req[-1][1]["blocks"]) == 1
            for err in (
                "channel_not_found",
                "not_in_channel",
                "is_archived",
                "cant_dm_bot",
                "user_not_found",
            ):
                resp["chat.postMessage"] = (200, _err(err))
                with pytest.raises(ImError, match="recipient_unavailable"):
                    await ad.send_text("D123", "hi")
            resp.clear()
        finally:
            await ad.close()

    asyncio.run(run())
    bad = (*CREDS.values(), s["wss_url"], "priv", "xapp-leak")
    assert all(v not in caplog.text for v in bad)


def test_dm_channel_isolation_callbacks_and_disconnect(
    demo: tuple, db: Session, pi_service: Any, slack_server: dict, monkeypatch: Any
) -> None:
    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    enc = encrypt_secret(json.dumps(CREDS))
    st = ImSetting(org_id=p.org_id, platform="slack", enabled=True, bot_identity=ID)
    st.credentials, st.updated_by_user_id = enc, p.user_id
    db.add(st)
    db.commit()
    enable_model(db, p.org_id)
    monkeypatch.setattr(core, "model_config", lambda _: pi_service.config)
    items = [payload(owner_statement="Slack经历")]
    call = {"name": "draft_update_request", "arguments": {"items": items}}
    pi_service.replies = [{"calls": [call]}, "请确认"]
    s, req = slack_server, slack_server["requests"]

    async def run() -> None:
        ad, g, for_oid = slack.Slack(p.org_id, CREDS), gateway.Gateway(engine), None
        try:
            assert await ad.test_connection() == ID

            async def pump(frame: dict, *, expect_private: bool | None = None) -> None:
                s["push"](frame)
                eid = frame.get("envelope_id")
                async for ev in ad.poll():
                    assert ev.org_id == p.org_id
                    for _ in range(200):
                        if not eid or any(
                            a.get("envelope_id") == eid for a in s["acks"]
                        ):
                            break
                        await asyncio.sleep(0.005)
                    assert not eid or any(
                        a.get("envelope_id") == eid for a in s["acks"]
                    )
                    if expect_private is not None:
                        assert ev.private is expect_private
                    await g.handle(ev, ID, enc, ad)

            await pump(_ev("e-ch", "EvCh", "群", ch="C999", ct="channel"))
            assert req[-1][1]["text"] == "请私聊我"
            for f in (
                _ev("e-bot", "EvBot", bot_id="B9"),
                _ev("e-edit", "EvEdit", subtype="message_changed"),
                _ev("e-bt", "EvBT", team="T_OTHER"),
                _ev("e-app", "EvApp", aid="A_OTHER"),
                _ev("e-au", "EvAu", auths=[{"team_id": "T_OTHER"}]),
                _act("e-ab", "D100", "1.1", "k", "9", team="T_OTHER"),
            ):
                s["push"](f)
            f_share = _ev(
                "e-file", "EvFile", None, subtype="file_share", files=[{"id": "1"}]
            )
            await pump(f_share)
            assert req[-1][1]["text"] == FILE_ERR
            assert any(a.get("envelope_id") == "e-bt" for a in s["acks"])
            code = binding.create_code(db, p).code
            bind_f = _ev("e-b1", "EvB1", f"绑定 {code}", auths=[{"team_id": "T_SYNTH"}])
            await pump(bind_f)
            assert "绑定成功" in req[-1][1]["text"]
            n_req = len(req)
            await pump({**bind_f, "envelope_id": "e-b2"})
            assert len(req) == n_req
            await pump(_ev("e-m1", "EvM1", "Slack经历"))
            q = select(ImAction).where(
                ImAction.org_id == p.org_id, col(ImAction.consumed_at).is_(None)
            )
            row = db.exec(q).first()
            assert row and row.action["action"] == "confirm_submit"
            assert db.get(BotSession, row.session_id).channel == "slack"
            req_id = UUID(str(row.action["request_id"]))
            s["channels"]["C_FAKE"] = False
            await pump(
                _act("e-bad", "C_FAKE", row.message_id, row.token, "1.1"),
                expect_private=False,
            )
            assert (
                r_obj := db.get(ProfileChangeRequest, req_id, populate_existing=True)
            ) and r_obj.status == "draft"
            for_org = db.exec(
                select(Organization).where(Organization.id != p.org_id)
            ).first()
            for_oid = for_org.id
            for_emp = db.exec(
                select(Employee).where(Employee.org_id == for_oid)
            ).first()
            p_for = _setup_slack(
                db,
                demo,
                org=for_oid,
                emp=for_emp.id,
                bot="T_FOR:B_FOR",
                uid="U_FOR",
                ch="D_FOR",
            )[0]
            p_oth = principal(db, p.org_id, demo[1]["E01"].id)
            c_oth = binding.create_code(db, p_oth).code
            assert binding.bind(db, p.org_id, "slack", "U_OTH", "D_OTH", ID, c_oth)
            for oid, bid, uid, ch, tok, eid in (
                (p_for.org_id, "T_FOR:B_FOR", "U_FOR", "D_FOR", row.token, "fg-org"),
                (p.org_id, ID, "U_OTH", "D_OTH", row.token, "fg-usr"),
                (p.org_id, ID, "U100", "D100", "bad-tok", "fg-tok"),
            ):
                bad = Event(
                    oid,
                    "slack",
                    eid,
                    uid,
                    ch,
                    True,
                    callback_id=eid,
                    token=tok,
                    message_id=row.message_id,
                )
                assert g.dispatch(bad, bid, enc) == "按钮无效或已过期，请重新查看。"
            db.refresh(row)
            r_obj = db.get(ProfileChangeRequest, req_id, populate_existing=True)
            assert row.consumed_at is None and r_obj and r_obj.status == "draft"
            s["channels"]["D100"] = True
            await pump(
                _act("e-ok", "D100", row.message_id, row.token, "2.2"),
                expect_private=True,
            )
            assert "D100" in [
                b.get("channel") for m, b in req if m == "conversations.info"
            ]
            r_obj = db.get(ProfileChangeRequest, req_id, populate_existing=True)
            assert r_obj and r_obj.status == "pending_review"
            upd = [b for m, b in req if m == "chat.update"]
            assert upd[-1]["ts"] == row.message_id
            assert r_obj.client_name == "内置助手（Slack）"

            async def poll_err(code_s: str, retry: bool) -> None:
                with pytest.raises(ImError) as e:
                    async for _ in ad.poll():
                        pass
                assert (e.value.code, e.value.retryable) == (code_s, retry)

            s["push"]({"type": "disconnect", "reason": "link_disabled"})
            await poll_err("network", True)
            assert ad.socket is None
            s["ws_app_id"] = "A_OTHER"
            await poll_err("credentials", False)
            assert not ad.socket
            s["ws_app_id"] = "A_SYNTH"
            g.identities["slack", "app:A_SYNTH"] = uuid4()
            await g.connect(p.org_id, "slack", enc)
            assert ("slack", ID) not in g.identities
        finally:
            if for_oid is not None:
                for m in (ImBindCode, ImBinding, ImSetting):
                    db.execute(delete(m).where(col(m.org_id) == for_oid))
                db.commit()
            await ad.close()
            await ad.close()
            assert ad.reader is None and ad.socket is None

    asyncio.run(run())


def test_handshake_cancel_and_backpressure(
    slack_server: dict, monkeypatch: Any
) -> None:
    s = slack_server

    async def run() -> None:
        ad = slack.Slack(uuid4(), CREDS)
        ad.events, ad._put_timeout = asyncio.Queue(maxsize=2), 0.02
        assert await ad.test_connection() == ID
        ws, _ = await ad._open_ws()
        ad.socket, ad.reader = ws, asyncio.create_task(ad._read())
        s["push"](_ev("e0", "Ev0", bot_id="B9"))
        for i in (1, 2, 3):
            s["push"](_ev(f"e{i}", f"Ev{i}", f"m{i}"))
        await asyncio.wait_for(ad.reader, 1)
        assert [a["envelope_id"] for a in s["acks"]] == ["e0", "e1", "e2"]
        got = [e.event_id for _ in (1, 2) async for e in ad.poll()]
        assert got == ["Ev1", "Ev2"]
        with pytest.raises(ImError, match="network"):
            async for _ in ad.poll():
                pass
        await ad.close()
        sockets, entered = [], asyncio.Event()

        async def recv() -> str:
            entered.set()
            return await asyncio.get_running_loop().create_future()

        async def fake_connect(_u: str, **_k: object) -> Any:
            async def close() -> None:
                sockets[-1].closed = True

            sockets.append(SimpleNamespace(closed=False, recv=recv, close=close))
            return sockets[-1]

        ad2 = slack.Slack(uuid4(), CREDS)
        ad2.app_id = "A_SYNTH"
        url_ok = {"ok": True, "url": s["wss_url"]}
        monkeypatch.setattr(ad2, "_api", lambda *_a, **_k: asyncio.sleep(0, url_ok))
        monkeypatch.setattr(slack, "connect", fake_connect)
        task = asyncio.create_task(ad2._open_ws())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled() and sockets[-1].closed
        for call in (ad2._open_ws(), ad2.poll().__anext__()):
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.05):
                    await call
            assert sockets[-1].closed
        await ad2.close()

    asyncio.run(run())


def test_gateway_backoff_resets_only_after_ready(
    demo: tuple, db: Session, monkeypatch: Any
) -> None:
    from app.domains.im.adapters.base import Event

    p = principal(db, demo[1]["E02"].org_id, demo[1]["E02"].id)
    enc, delays = encrypt_secret(json.dumps(CREDS)), []

    async def fake_sleep(sec: float) -> None:
        delays.append(sec)
        if len(delays) >= 4:
            raise asyncio.CancelledError()

    async def noop(*_a: Any) -> Any:
        return ID

    g = gateway.Gateway(engine)
    monkeypatch.setattr(g, "connection_state", lambda *_a: True)
    monkeypatch.setattr(g, "handle", noop)
    monkeypatch.setattr(gateway.asyncio, "sleep", fake_sleep)
    key = (p.org_id, "slack")
    for target, expected in ((None, [1, 2, 4, 8]), (3, [1, 2, 1])):
        calls = 0

        async def fake_poll(t: int | None = target) -> Any:
            nonlocal calls
            calls += 1
            if t and calls == t:
                yield Event(p.org_id, "slack", "ev-rdy", "U1", "D1", True, "hi")
                assert key not in g.restart_delays
            done = bool(t and calls > t)
            raise ImError("credentials" if done else "network", retryable=not done)

        delays.clear()
        g.restart_delays[key] = 8
        fake = SimpleNamespace(
            app_id="A_SYNTH", test_connection=noop, poll=fake_poll, close=noop
        )
        monkeypatch.setitem(gateway.ADAPTERS, "slack", lambda *_a, f=fake: f)
        with suppress(asyncio.CancelledError):
            asyncio.run(g.connect(p.org_id, "slack", enc))
        assert delays == expected and ((key not in g.restart_delays) == bool(target))


def test_gateway_poll_drains_on_overload_and_keeps_cancel(
    slack_server: dict, monkeypatch: Any
) -> None:
    s = slack_server

    async def run() -> None:
        ad = slack.Slack(uuid4(), CREDS)
        ad.events, ad._put_timeout = asyncio.Queue(maxsize=2), 0.02
        assert await ad.test_connection() == ID
        ws, _ = await ad._open_ws()
        ad.socket, ad.reader = ws, asyncio.create_task(ad._read())
        for i in ("0", "1", "2"):
            s["push"](_ev(i, i, f"m{i}"))
        await asyncio.wait_for(ad.reader, 1)
        assert [a["envelope_id"] for a in s["acks"]] == ["0", "1"]
        g, started, completed = gateway.Gateway(engine), [], []

        async def handle_ok(ev: Any, *_a: object) -> None:
            started.append(ev.event_id)
            await asyncio.sleep(0.02)
            completed.append(ev.event_id)

        monkeypatch.setattr(g, "handle", handle_ok)
        with pytest.raises(ImError) as err:
            await g.poll(ad, ID, "enc")
        assert (started, completed) == (["0", "1"], ["0", "1"])
        assert ad.events.empty()
        assert (err.value.code, err.value.retryable) == ("network", True)
        await ad.close()

        ad2 = slack.Slack(uuid4(), CREDS)
        ad2.events, ad2._put_timeout = asyncio.Queue(maxsize=2), 0.02
        assert await ad2.test_connection() == ID
        ws2, _ = await ad2._open_ws()
        ad2.socket, ad2.reader = ws2, asyncio.create_task(ad2._read())
        for i in ("0", "1", "2"):
            s["push"](_ev(f"c{i}", i, f"m{i}"))
        await asyncio.wait_for(ad2.reader, 1)
        entered, child_cancelled = asyncio.Event(), False

        async def handle_hang(*_a: object) -> None:
            nonlocal child_cancelled
            entered.set()
            try:
                await asyncio.get_running_loop().create_future()
            except asyncio.CancelledError:
                child_cancelled = True
                raise

        monkeypatch.setattr(g, "handle", handle_hang)
        task = asyncio.create_task(g.poll(ad2, ID, "enc"))
        await entered.wait()
        await asyncio.sleep(0.01)
        assert ad2.events.empty()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert child_cancelled and task.cancelled()
        await ad2.close()

    asyncio.run(run())


def _setup_slack(
    db: Session,
    demo: tuple,
    *,
    auto: bool = True,
    bind_user: bool = False,
    org: UUID | None = None,
    emp: UUID | None = None,
    bot: str = ID,
    uid: str = "U100",
    ch: str = "D100",
) -> tuple[Any, ImSetting]:
    p = principal(db, org or demo[1]["E02"].org_id, emp or demo[1]["E02"].id)
    st = ImSetting(
        org_id=p.org_id,
        platform="slack",
        enabled=True,
        email_auto_bind=auto,
        bot_identity=bot,
        credentials=encrypt_secret(json.dumps(CREDS)),
        updated_by_user_id=p.user_id,
    )
    db.add(st)
    db.commit()
    if bind_user or org is not None:
        code = binding.create_code(db, p).code
        assert binding.bind(db, p.org_id, "slack", uid, ch, bot, code)
    return p, st


async def _pump1(
    ad: slack.Slack, g: gateway.Gateway, s: dict, cred: str, f: dict
) -> None:
    s["push"](f)
    await g.handle(await ad.poll().__anext__(), ID, cred, ad)


async def _run_frame(p: Any, s: dict, cred: str, f: dict) -> None:
    ad, g = slack.Slack(p.org_id, CREDS), gateway.Gateway(engine)
    try:
        assert await ad.test_connection() == ID
        await _pump1(ad, g, s, cred, f)
    finally:
        await ad.close()


def test_slack_enterprise_email_edge_cases(
    slack_server: dict, monkeypatch: Any, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    s, resp = slack_server, slack_server["responses"]

    async def run() -> None:
        ad = slack.Slack(uuid4(), CREDS)
        try:
            assert await ad.enterprise_email("") is None
            for email in ("", "no-at"):
                s["user_email"] = email
                assert await ad.enterprise_email("U100") is None
            for flag in ("deleted", "is_bot"):
                s["users"]["U100"] = {
                    "id": "U100",
                    flag: True,
                    "profile": {"email": "a@b.com"},
                }
                assert await ad.enterprise_email("U100") is None
            s["users"].clear()
            for raw in (_err("missing_scope"), b"{bad-json"):
                resp["users.info"] = (200, raw)
                assert await ad.enterprise_email("U100") is None
            resp.clear()
            monkeypatch.setattr(
                ad.client, "request", lambda *_a, **_k: asyncio.sleep(0)
            )
            assert await ad.enterprise_email("U100") is None
        finally:
            await ad.close()

    asyncio.run(run())
    assert all(v not in caplog.text for v in (*CREDS.values(),))


@pytest.mark.parametrize(
    "case", "match disabled missing_scope mismatch duplicate departed foreign".split()
)
def test_slack_email_binding(
    demo: tuple, db: Session, slack_server: dict, caplog: Any, case: str
) -> None:
    caplog.set_level(logging.DEBUG)
    p, st = _setup_slack(db, demo, auto=(case != "disabled"))
    emp = db.get(Employee, p.employee_id)
    assert emp is not None
    emp.work_email = "Work@Example.com"
    s, req = slack_server, slack_server["requests"]
    s["user_email"] = "unknown@x.com" if case == "mismatch" else "work@example.COM"
    if case == "missing_scope":
        s["responses"]["users.info"] = (200, _err("missing_scope"))
    elif case == "departed":
        emp.employment_status = EmploymentStatus.INACTIVE
    elif case == "duplicate":
        other = db.get(Employee, demo[1]["E01"].id)
        assert other is not None
        other.work_email = "work@example.com"
        db.add(other)
    elif case == "foreign":
        s["user_email"] = "foreign-only@example.com"
        for_org = db.exec(
            select(Organization).where(Organization.id != p.org_id)
        ).first()
        other = db.exec(select(Employee).where(Employee.org_id == for_org.id)).first()
        assert other is not None
        other.work_email = s["user_email"]
        db.add(other)
    db.add(emp)
    db.commit()

    async def run() -> None:
        ad, g = slack.Slack(p.org_id, CREDS), gateway.Gateway(engine)
        try:
            assert await ad.test_connection() == ID
            await _pump1(ad, g, s, st.credentials, _ev("e-em", "EvEm", "hello"))
            rows = db.exec(select(ImBinding).where(ImBinding.org_id == p.org_id)).all()
            assert bool(rows) == (case == "match")
            ok_msg = "已自动绑定你的企业账号（可在网页「设置 → 连接与集成」解绑），请直接发消息即可。"
            assert req[-1][1]["text"] == (ok_msg if case == "match" else binding.GUIDE)
            if case == "match":
                assert (
                    rows[0].bound_via == "email"
                    and rows[0].employee_id == p.employee_id
                )
                cnt = len(req)
                await _pump1(
                    ad, g, s, st.credentials, _ev("e-em2", "EvEm2", "绑定 000000")
                )
                assert not any(m == "users.info" for m, _ in req[cnt:])
            if case == "disabled":
                assert not any(m == "users.info" for m, _ in req)
        finally:
            await ad.close()

    asyncio.run(run())
    assert all(v not in caplog.text for v in CREDS.values())


@pytest.mark.parametrize(
    "case", "png_dm txt_caption url_private same_host_redir cdn_redir".split()
)
def test_slack_attachments_and_redirects(
    demo: tuple,
    db: Session,
    slack_server: dict,
    monkeypatch: Any,
    caplog: Any,
    case: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    p, st = _setup_slack(db, demo, bind_user=True)
    enable_model(db, p.org_id)
    calls: list[dict[str, Any]] = []

    def run_turn(*_a: object, **kw: Any) -> Any:
        calls.append(kw)
        return core.pi_client.TurnResult(
            text="收到", stop_reason="stop", model_calls=1, tool_calls=0
        )

    monkeypatch.setattr(core.pi_client, "run_turn", run_turn)
    monkeypatch.setattr(core, "supports_images", lambda _: True)
    s, is_img = slack_server, case in ("png_dm", "same_host_redir", "cdn_redir")
    raw = PNG_BYTES if is_img else b"hello slack attachment"
    fname = "shot.png" if is_img else "notes.txt"
    url_key = "url_private" if case == "url_private" else "url_private_download"
    path = f"/files-pri/T1-F1/{fname}"
    if case in ("same_host_redir", "cdn_redir"):
        host = "files.slack.com" if case == "same_host_redir" else "cdn.slack-edge.com"
        dpath = "/cdn/shot.png" if case == "same_host_redir" else "/t1/shot.png"
        loc = dpath if case == "same_host_redir" else f"https://{host}{dpath}"
        s["files"][("files.slack.com", path)] = (302, {"Location": loc}, b"")
        s["files"][(host, dpath)] = (200, {}, raw)
    else:
        ct = "image/png" if is_img else "text/plain"
        s["files"][("files.slack.com", path)] = (200, {"Content-Type": ct}, raw)

    txt, sub = ("请看附件", None) if case == "txt_caption" else (None, "file_share")
    fobj = {
        "id": "F1",
        "name": fname,
        url_key: f"https://files.slack.com{path}",
        "size": len(raw),
    }
    asyncio.run(
        _run_frame(
            p, s, st.credentials, _ev("e-att", "EvAtt", txt, subtype=sub, files=[fobj])
        )
    )
    saved = db.exec(select(BotAttachment).where(BotAttachment.org_id == p.org_id)).one()
    assert b64decode(decrypt_secret(saved.ciphertext)) == raw
    assert saved.kind == ("image" if is_img else "file") and len(calls) == 1
    if case in ("same_host_redir", "cdn_redir"):
        reqs = s["file_requests"]
        assert len(reqs) == 2 and "authorization" in reqs[0][2]
        assert ("authorization" in reqs[1][2]) == (case == "same_host_redir")
    if case == "png_dm":
        sess = actions.conversation(
            db, p, Event(p.org_id, "slack", "lk", external_chat_id="D100"), ID
        )
        with pytest.raises(attachments.AttachmentError):
            attachments.prepare(
                db, p, "bot", store.create_session(db, p).id, [saved.id], "x"
            )
        with pytest.raises(store.BotSessionNotFound):
            attachments.prepare(
                db, replace(p, org_id=uuid4()), "bot", sess.id, [saved.id], "x"
            )
    assert all(
        x not in caplog.text
        for x in (*CREDS.values(), "files.slack.com", "slack-edge.com")
    )


def test_slack_attachment_ssrf_and_adapter_errors(
    slack_server: dict, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    s, base = slack_server, "https://files.slack.com/files-pri/T1-F1/doc.txt"
    urls = (
        "http://169.254.169.254/latest/meta-data https://169.254.169.254/a.txt "
        "https://evil.example.com/a.txt https://files.slack.com.evil.com/a.txt "
        "https://user:pass@files.slack.com/a.txt https://files.slack.com:8443/a.txt "
        "https://localhost/a.txt https://cdn.slack-edge.com/a.txt"
    ).split()

    class _BigStream(httpx.AsyncByteStream):
        reads, closed = 0, False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            self.reads += 1
            yield b"x" * (5 * 1024 * 1024)
            self.reads += 1
            yield b"x" * (64 * 1024)
            pytest.fail("Stream read beyond image limit")

        async def aclose(self) -> None:
            self.closed = True

    stream_res = _BigStream()

    async def run() -> None:
        ad = slack.Slack(uuid4(), CREDS)

        async def err_for(
            eid: str, files: list[dict] | None = None, **kw: Any
        ) -> str | None:
            name, url, sz = kw.pop("name", "d.txt"), kw.pop("u", base), kw.pop("sz", 0)
            fs = (
                [
                    {
                        "name": name,
                        "url_private_download": url,
                        **({"size": sz} if sz else {}),
                    }
                ]
                if files is None
                else files
            )
            s["push"](_ev(eid, f"E{eid}", None, subtype="file_share", files=fs, **kw))
            return (await ad.poll().__anext__()).attachment_error

        try:
            assert await ad.test_connection() == ID
            for i, bad_url in enumerate(urls):
                assert await err_for(f"u{i}", u=bad_url) == FILE_ERR
            assert await err_for("eg", ch="C9", ct="channel") == "请私聊我"
            assert await err_for("ee", files=[]) == FILE_ERR
            assert await err_for("eb", name="evil.exe") == "不支持的附件类型"
            assert await err_for("em", name="i.png", sz=5 * 1024 * 1024 + 1) == SIZE_ERR
            assert s["file_requests"] == []
            loc, cth, clh = "Location", "Content-Type", "Content-Length"
            bad_cl = str(5 * 1024 * 1024 + 1)
            for eid, name, st_c, hdrs, body, exp in [
                (
                    "re",
                    "d.txt",
                    302,
                    {loc: "https://evil.example.com/x"},
                    b"",
                    FILE_ERR,
                ),
                ("rh", "d.txt", 302, {loc: "http://127.0.0.1:8000/x"}, b"", FILE_ERR),
                ("rl", "d.txt", 302, {loc: base}, b"", FILE_ERR),
                ("ph", "d.txt", 200, {cth: "text/html"}, b"<html>", PERM_ERR),
                ("bm", "f.png", 200, {}, b"not-png", "不支持的附件类型"),
                ("cl", "i.png", 200, {clh: bad_cl}, b"", SIZE_ERR),
            ]:
                s["file_status"], s["file_headers"], s["file_body"] = st_c, hdrs, body
                assert await err_for(eid, name=name) == exp
            assert sum(1 for _, p, _ in s["file_requests"] if "doc.txt" in p) >= 4
            s["file_status"], s["file_headers"], s["file_stream"] = 200, {}, stream_res
            assert await err_for("st", name="i.png") == SIZE_ERR
            assert stream_res.reads == 2 and stream_res.closed
        finally:
            await ad.close()

    asyncio.run(run())
    assert all(
        x not in caplog.text
        for x in (*CREDS.values(), "files.slack.com", "evil.example.com", *urls)
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [("perm_403", PERM_ERR), ("quota", "附件总量已达上限"), ("group", "请私聊我")],
)
def test_slack_attachment_gateway_rejections(
    demo: tuple,
    db: Session,
    slack_server: dict,
    monkeypatch: Any,
    case: str,
    expected: str,
) -> None:
    p, st = _setup_slack(db, demo, bind_user=True)
    s, req = slack_server, slack_server["requests"]
    fobj = {
        "id": "F1",
        "name": "doc.txt",
        "url_private_download": "https://files.slack.com/files-pri/T1-F1/doc.txt",
    }
    if case == "perm_403":
        s["file_status"] = 403
    elif case == "quota":
        s["file_body"] = b"ok"
        monkeypatch.setattr(attachments, "USER_LIMIT", 0)
    ch, ct = ("C9", "channel") if case == "group" else ("D100", "im")
    f = _ev("e-r", "EvR", None, ch=ch, ct=ct, subtype="file_share", files=[fobj])
    asyncio.run(_run_frame(p, s, st.credentials, f))
    assert expected in req[-1][1]["text"]
    assert not db.exec(
        select(BotAttachment).where(BotAttachment.org_id == p.org_id)
    ).all()
    if case == "group":
        assert s["file_requests"] == []


def test_slack_file_selection(slack_server: dict) -> None:
    async def run() -> None:
        ad, s = slack.Slack(uuid4(), CREDS), slack_server
        try:
            assert await ad.test_connection() == ID
            s["file_body"] = b"notes"
            good = {
                "name": "notes.txt",
                "url_private_download": "https://files.slack.com/notes.txt",
            }
            s["push"](
                _ev(
                    "es1",
                    "Es1",
                    None,
                    subtype="file_share",
                    files=[{"name": "missing.txt"}, good],
                )
            )
            ev1 = await asyncio.wait_for(ad.poll().__anext__(), 1)
            assert ev1.attachment and ev1.attachment.filename == "notes.txt"
            assert ev1.attachment.content == b"notes" and ev1.attachment_error is None
            s["push"](_ev("es2", "Es2", None, subtype=None, files=[]))
            assert (
                await asyncio.wait_for(ad.poll().__anext__(), 1)
            ).attachment_error == FILE_ERR
        finally:
            await ad.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("code", "retryable"), [("invalid_response", False), ("timeout", True)]
)
def test_slack_gateway_fault_isolation_and_reconnect(
    demo: tuple,
    db: Session,
    slack_server: dict,
    monkeypatch: Any,
    caplog: Any,
    code: str,
    retryable: bool,
) -> None:
    p, st = _setup_slack(db, demo, bind_user=True)
    g, s, req, b_done = (
        gateway.Gateway(engine),
        slack_server,
        slack_server["requests"],
        asyncio.Event(),
    )
    monkeypatch.setattr(
        g,
        "dispatch",
        lambda ev, *_a: "fail-a" if ev.external_user_id == "U_A" else "ok-b",
    )

    async def run() -> None:
        ad, orig_send = slack.Slack(p.org_id, CREDS), None
        orig_send = ad.send_text

        async def guarded_send(ch: str, body: str) -> None:
            if ch == "D_A" and body == "fail-a":
                raise ImError(code, retryable=retryable)
            await orig_send(ch, body)
            if ch == "D_B" and body == "ok-b":
                b_done.set()

        monkeypatch.setattr(ad, "send_text", guarded_send)
        assert await ad.test_connection() == ID
        s["push"](_ev("ea", "EvA", "hi-a", user="U_A", ch="D_A"))
        s["push"](_ev("eb", "EvB", "hi-b", user="U_B", ch="D_B"))
        task = asyncio.create_task(g.poll(ad, ID, st.credentials))
        try:
            async with asyncio.timeout(2):
                await b_done.wait()
                while f"code={code}" not in caplog.text:
                    await asyncio.sleep(0.005)
            assert not task.done()
            assert any(
                m == "chat.postMessage" and b.get("channel") == "D_B" for m, b in req
            )
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await ad.close()

    asyncio.run(run())


@pytest.mark.usefixtures("slack_server")
@pytest.mark.parametrize("mode", ["rotate_creds", "disable"])
def test_slack_cred_change_and_disable(demo: tuple, db: Session, mode: str) -> None:
    p, _ = _setup_slack(db, demo, bind_user=True)
    add_item(
        db,
        InboxItem(
            org_id=p.org_id,
            recipient_employee_id=p.employee_id,
            kind=InboxKind.QUESTION,
            message="合成",
        ),
    )
    db.commit()
    g, key = gateway.Gateway(engine), (p.org_id, "slack")

    async def wait_tok(tok: str) -> None:
        async with asyncio.timeout(2):
            while (
                key not in g.adapters
                or g.adapters[key][1].socket is None
                or g.adapters[key][1].credentials["bot_token"] != tok
            ):
                await asyncio.sleep(0.005)

    async def run() -> None:
        try:
            await g.refresh()
            old_task = g.tasks[key][1]
            await wait_tok(CREDS["bot_token"])
            if mode == "rotate_creds":
                creds = {
                    "app_token": SecretStr("xapp-1-new"),
                    "bot_token": SecretStr("xoxb-new"),
                }
                body = ImSettingUpdate(
                    enabled=True,
                    email_auto_bind=True,
                    data_transfer_acknowledged=True,
                    credentials=creds,
                )
            else:
                body = ImSettingUpdate(
                    enabled=False, email_auto_bind=False, credentials={}
                )
            save_setting(db, p, "slack", body)
            await g.refresh()
            assert old_task.done()
            if mode == "rotate_creds":
                assert key in g.tasks and g.tasks[key][1] is not old_task
                await wait_tok("xoxb-new")
            else:
                assert key not in g.tasks and key not in g.adapters
        finally:
            for _, t in g.tasks.values():
                t.cancel()
            await asyncio.gather(
                *(t for _, t in g.tasks.values()), return_exceptions=True
            )

    asyncio.run(run())
    note = db.exec(
        select(ImNotification).where(ImNotification.org_id == p.org_id)
    ).one()
    assert note.status == "failed" and note.last_error_code == "cancelled"


class _FakeDisconnectWS:
    def __init__(self, frames: list[str], mode: str) -> None:
        self._frames, self._mode = frames, mode
        self.acks: list[str] = []
        self.closed = False

    async def recv(self) -> str:
        return json.dumps({"type": "hello", "connection_info": {"app_id": "A_SYNTH"}})

    async def send(self, raw: str) -> None:
        self.acks.append(json.loads(raw)["envelope_id"])

    async def close(self) -> None:
        self.closed = True

    def __aiter__(self) -> AsyncIterator[str]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[str]:
        for raw in self._frames:
            yield raw
        if self._mode == "ws_error":
            raise WebSocketException("ws drop")


@pytest.mark.parametrize("disconnect_mode", ["eof", "ws_error"])
def test_gateway_poll_drains_on_ws_disconnect_and_keeps_cancel(
    slack_server: dict, monkeypatch: Any, disconnect_mode: str
) -> None:
    req = slack_server["requests"]
    frames = [
        json.dumps(_ev("e1", "Ev1", "msg1")),
        json.dumps(_ev("e2", "Ev2", "msg2")),
    ]

    async def run() -> None:
        ws1 = _FakeDisconnectWS(frames, disconnect_mode)
        monkeypatch.setattr(slack, "connect", lambda *_a, **_k: asyncio.sleep(0, ws1))
        ad = slack.Slack(uuid4(), CREDS)
        ad.app_id, ad.team_id = "A_SYNTH", "T_SYNTH"
        g, started, completed = gateway.Gateway(engine), [], []

        async def handle_http(ev: Event, *_a: object) -> None:
            started.append(ev.event_id)
            await asyncio.sleep(0.02)
            await ad.send_text(ev.external_chat_id, f"reply:{ev.event_id}")
            completed.append(ev.event_id)

        monkeypatch.setattr(g, "handle", handle_http)
        with pytest.raises(ImError) as err:
            await g.poll(ad, ID, "enc")
        assert ws1.acks == ["e1", "e2"]
        assert (started, completed) == (["Ev1", "Ev2"], ["Ev1", "Ev2"])
        assert [b["text"] for m, b in req if m == "chat.postMessage"] == [
            "reply:Ev1",
            "reply:Ev2",
        ]
        assert (err.value.code, err.value.retryable, err.value.drain) == (
            "network",
            True,
            True,
        )
        assert ws1.closed and ad.socket is None
        await ad.close()

        ws2 = _FakeDisconnectWS(frames, disconnect_mode)
        monkeypatch.setattr(slack, "connect", lambda *_a, **_k: asyncio.sleep(0, ws2))
        ad2 = slack.Slack(uuid4(), CREDS)
        ad2.app_id, ad2.team_id = "A_SYNTH", "T_SYNTH"
        entered, child_cancelled = asyncio.Event(), False

        async def handle_hang(*_a: object) -> None:
            nonlocal child_cancelled
            entered.set()
            try:
                await asyncio.get_running_loop().create_future()
            except asyncio.CancelledError:
                child_cancelled = True
                raise

        monkeypatch.setattr(g, "handle", handle_hang)
        task = asyncio.create_task(g.poll(ad2, ID, "enc"))
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert child_cancelled and task.cancelled()
        await ad2.close()
        assert (
            ad2.reader is None
            and ad2.socket is None
            and ws2.closed
            and ad2.client.is_closed
            and ad2.file_client.is_closed
        )

    asyncio.run(run())


def test_slack_plain_text_roundtrip_and_escaping(slack_server: dict) -> None:
    s, req = slack_server, slack_server["requests"]
    msg = "R&D <https://x.example|看这里> *粗体*"
    escaped = "R&amp;D &lt;https://x.example|看这里&gt; *粗体*"
    plain_flags = {"mrkdwn": False, "unfurl_links": False, "unfurl_media": False}

    async def run() -> None:
        ad = slack.Slack(uuid4(), CREDS)
        try:
            assert await ad.test_connection() == ID
            await ad.send_text("D123", msg)
            assert req[-1][0] == "chat.postMessage"
            assert req[-1][1] == {"channel": "D123", "text": escaped, **plain_flags}

            await ad.send_text("D123", "a" * 2999 + "&" + "b" * 10)
            assert req[-2][1]["text"].endswith("&amp;")
            assert req[-1][1]["text"] == "b" * 10
            assert all(req[i][1]["mrkdwn"] is False for i in (-2, -1))

            await ad.render(
                "D123",
                msg,
                [("确认 & 继续", "t1")],
                links=[("网", "https://ex.invalid")],
            )
            pl = req[-1][1]
            assert req[-1][0] == "chat.postMessage"
            assert pl["text"] == escaped
            assert all(pl[k] is False for k in plain_flags)
            assert pl["blocks"][0]["text"] == {"type": "plain_text", "text": msg}

            await ad.render(
                "D123",
                "x" * 2900,
                [("c", "t")],
                links=[("w", "https://ex.invalid/" + "a" * 8000)],
            )
            assert req[-1][1]["text"] == LONG_ERR
            assert all(req[-1][1][k] is False for k in plain_flags)

            await ad.clear_buttons("D123", "1700000000.000001")
            upd = req[-1][1]
            assert req[-1][0] == "chat.update"
            assert upd["text"] == "已处理，请查看后续消息。"
            assert all(upd[k] is False for k in plain_flags)

            s["push"](
                _ev("e-in", "EvIn", "R&amp;D &lt;tag&gt; &amp;lt;literal&amp;gt;")
            )
            ev = await asyncio.wait_for(ad.poll().__anext__(), 1)
            assert ev.text == "R&D <tag> &lt;literal&gt;"

            pending = ad._parse(
                _ev(
                    "e-fc",
                    "EvFc",
                    "R&amp;D &lt;tag&gt;",
                    subtype="file_share",
                    files=[{"url_private_download": "https://files.slack.com/a.txt"}],
                ),
                "e-fc",
            )
            assert isinstance(pending, slack._PendingFile)
            assert pending.event.text == "R&D <tag>"
        finally:
            await ad.close()

    asyncio.run(run())
    for sample in (msg, "R&D <tag> &lt;literal&gt;", "&amp;&lt;&gt;", "plain"):
        assert slack._unescape_slack_text(slack._escape_slack_text(sample)) == sample
