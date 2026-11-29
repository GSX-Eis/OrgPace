import asyncio
import json
import logging
from contextlib import suppress
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sentry_sdk
from sqlmodel import Session, col, select

from app.core.db import engine
from app.core.observability import before_breadcrumb
from app.core.secrets import encrypt_secret
from app.domains.bot import core
from app.domains.bot.models import BotSession
from app.domains.change_request.models import ProfileChangeRequest
from app.domains.im import binding, gateway
from app.domains.im.adapters import slack
from app.domains.im.adapters.base import ImError
from app.domains.im.models import ImAction, ImSetting
from tests.api.routes.test_employee_requests import payload
from tests.domains.test_bot_core import enable as enable_model
from tests.domains.test_im_gateway import principal

pytestmark = pytest.mark.usefixtures("reset_login_attempts")
CREDS = {"app_token": "xapp-1-synth-app", "bot_token": "xoxb-synth-bot"}
ID = "T_SYNTH:B_SYNTH"
AUTH, BOT, OPEN = "auth.test", "bots.info", "apps.connections.open"
LONG_ERR = "内容较长，请在网页查看完整内容并操作。"
NO_FILE = "该入口暂不支持文件，请在网页上传"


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
        ad, g = slack.Slack(p.org_id, CREDS), gateway.Gateway(engine)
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
            assert req[-1][1]["text"] == NO_FILE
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
            for ch, ok_im, eid, ats, st_s in (
                ("C_FAKE", False, "e-bad", "1.1", "draft"),
                ("D100", True, "e-ok", "2.2", "pending_review"),
            ):
                s["channels"][ch] = ok_im
                act_f = _act(eid, ch, row.message_id, row.token, ats)
                await pump(act_f, expect_private=ok_im)
                ci = [b.get("channel") for m, b in req if m == "conversations.info"]
                assert ch in ci
                r_obj = db.get(ProfileChangeRequest, req_id, populate_existing=True)
                assert r_obj and r_obj.status == st_s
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
    for target, expected in ((None, [1, 2, 4, 8]), (3, [1, 2, 1])):
        calls = 0

        async def fake_poll(t: int | None = target) -> Any:
            nonlocal calls
            calls += 1
            if t and calls == t:
                yield Event(p.org_id, "slack", "ev-rdy", "U1", "D1", True, "hi")
            done = bool(t and calls > t)
            raise ImError("credentials" if done else "network", retryable=not done)

        delays.clear()
        fake = SimpleNamespace(
            app_id="A_SYNTH", test_connection=noop, poll=fake_poll, close=noop
        )
        monkeypatch.setitem(gateway.ADAPTERS, "slack", lambda *_a, f=fake: f)
        with suppress(asyncio.CancelledError):
            asyncio.run(g.connect(p.org_id, "slack", enc))
        assert delays == expected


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
