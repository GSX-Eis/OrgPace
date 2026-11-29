import json
import logging
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from websockets.sync.server import ServerConnection, serve

from app.domains.im.adapters import slack, telegram


@pytest.fixture
def telegram_server(monkeypatch: pytest.MonkeyPatch) -> Generator[dict]:
    state = {
        "status": 200,
        "body": None,
        "paths": [],
        "requests": [],
        "updates": [],
        "webhook": "",
        "bot_id": 12345,
        "responses": {},
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.handle_request({})

        def do_POST(self) -> None:
            self.handle_request(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )

        def handle_request(self, body: dict) -> None:
            method = self.path.rsplit("/", 1)[-1]
            state["paths"].append(self.path)
            state["requests"].append((method, body))
            result = {
                "getMe": {"id": state["bot_id"], "is_bot": True},
                "getWebhookInfo": {"url": state["webhook"]},
                "getUpdates": list(state["updates"]),
                "sendMessage": {"message_id": 1},
            }.get(method)
            status, response = state["responses"].get(
                method, (state["status"], state["body"])
            )
            self.send_response(status)
            self.end_headers()
            try:
                self.wfile.write(
                    response
                    if response is not None
                    else json.dumps({"ok": True, "result": result}).encode()
                )
            except BrokenPipeError, ConnectionResetError:
                pass

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    original = httpx.AsyncClient.__init__

    def connect(client: httpx.AsyncClient, **kwargs: object) -> None:
        base = str(kwargs.pop("base_url"))
        assert base.startswith("https://api.telegram.org/bot")
        assert kwargs["timeout"] == 40
        original(
            client,
            base_url=base.replace(
                "https://api.telegram.org", f"http://127.0.0.1:{server.server_port}"
            ),
            **kwargs,
        )

    monkeypatch.setattr(telegram.httpx.AsyncClient, "__init__", connect)
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def slack_server(monkeypatch: pytest.MonkeyPatch) -> Generator[dict[str, Any]]:
    socks: list[ServerConnection] = []
    lock, ack_ev, q = threading.Lock(), threading.Event(), []
    st: dict[str, Any] = {
        "paths": [],
        "requests": [],
        "acks": [],
        "responses": {},
        "channels": {},
        "app_id": "A_SYNTH",
        "ws_app_id": "A_SYNTH",
        "hello": None,
        "wss_url": "wss://slack-socket.invalid/link",
        "ts_seq": 0,
        "ack_event": ack_ev,
    }
    st["push"] = lambda f: _push(f)

    def _push(f: dict[str, Any]) -> None:
        with lock:
            while socks:
                try:
                    socks[-1].send(json.dumps(f))
                    return
                except Exception:
                    socks.pop()
            q.append(f)

    def handle_ws(ws: ServerConnection) -> None:
        with lock:
            socks.append(ws)
            pend, q[:] = list(q), []
        dflt = {"type": "hello", "connection_info": {"app_id": st["ws_app_id"]}}
        hi = st["hello"] or dflt
        ws.send(hi if isinstance(hi, str) else json.dumps(hi))
        for frame in pend:
            ws.send(json.dumps(frame))
        try:
            for raw in ws:
                st["acks"].append(json.loads(raw))
                ack_ev.set()
        except Exception:
            pass
        finally:
            with lock:
                if ws in socks:
                    socks.remove(ws)

    ws_srv = serve(handle_ws, "127.0.0.1", 0, logger=logging.Logger("s", level=50))
    ws_t = Thread(target=ws_srv.serve_forever, daemon=True)
    ws_t.start()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            p = urlparse(self.path)
            self._reply(p.path, {k: v[0] for k, v in parse_qs(p.query).items()})

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(n) or b"{}"
            self._reply(urlparse(self.path).path, json.loads(raw))

        def _reply(self, path: str, body: dict[str, Any]) -> None:
            m, ch = path.rsplit("/", 1)[-1], str(body.get("channel", ""))
            st["paths"].append(self.path)
            st["requests"].append((m, body))
            st["ts_seq"] += m == "chat.postMessage"
            bot = {"id": body.get("bot", "B_SYNTH"), "app_id": st["app_id"]}
            im = {"id": ch, "is_im": st["channels"].get(ch, True)}
            ts = f"1700000000.{st['ts_seq']:06d}"
            ok = {
                "auth.test": {
                    "team_id": "T_SYNTH",
                    "bot_id": "B_SYNTH",
                    "user_id": "U_BOT",
                },
                "bots.info": {"bot": bot},
                "apps.connections.open": {"url": st["wss_url"]},
                "conversations.info": {"channel": im},
                "chat.postMessage": {"ts": ts, "channel": ch},
                "chat.update": {"ts": body.get("ts"), "channel": ch},
            }[m]
            code, raw = st["responses"].get(m, (200, None))
            self.send_response(code)
            self.end_headers()
            try:
                self.wfile.write(raw or json.dumps({"ok": True, **ok}).encode())
            except BrokenPipeError, ConnectionResetError:
                pass

        def log_message(self, _fmt: str, *_args: object) -> None:
            pass

    http_srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http_t = Thread(target=http_srv.serve_forever, daemon=True)
    http_t.start()
    orig_init, orig_conn = httpx.AsyncClient.__init__, slack.connect

    def init_client(client: httpx.AsyncClient, **kw: object) -> None:
        assert str(kw.pop("base_url")) == "https://slack.com/api/"
        url = f"http://127.0.0.1:{http_srv.server_port}/api/"
        orig_init(client, base_url=url, **kw)

    def connect_ws(_url: object, **kw: object) -> Any:
        url = f"ws://127.0.0.1:{ws_srv.socket.getsockname()[1]}"
        return orig_conn(url, proxy=None, **kw)

    monkeypatch.setattr(slack.httpx.AsyncClient, "__init__", init_client)
    monkeypatch.setattr(slack, "connect", connect_ws)
    try:
        yield st
    finally:
        ws_srv.shutdown()
        http_srv.shutdown()
        http_srv.server_close()
        for t in (ws_t, http_t):
            t.join(timeout=2)
