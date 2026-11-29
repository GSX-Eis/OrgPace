import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import replace
from typing import Any, ClassVar
from uuid import UUID

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from app.domains.im.adapters.base import Event, ImError
from app.domains.im.schemas import Platform
from app.i18n import tr

logger = logging.getLogger(__name__)
_SECRET_RE = re.compile(r"xapp-|xoxb-|apps\.connections\.open")
_AUTH_ERRS = (
    "account_inactive access_denied bot_not_found ekm_access_denied "
    "forbidden_team invalid_auth missing_scope not_allowed_token_type "
    "not_authed team_added_to_org token_expired token_revoked".split()
)
_RETRY_ERRS = "fatal_error internal_error request_timeout service_unavailable".split()
_RCPT_ERRS = frozenset(
    "cant_dm_bot cant_update_message channel_not_found is_archived "
    "message_not_found not_in_channel user_not_found".split()
)
_ERR_MAP: dict[str, tuple[str, bool]] = {
    **dict.fromkeys(_AUTH_ERRS, ("credentials", False)),
    "ratelimited": ("rate_limited", True),
    **dict.fromkeys(_RETRY_ERRS, ("unavailable", True)),
}
_STATUS_ERR = {
    401: ("credentials", False),
    403: ("credentials", False),
    429: ("rate_limited", True),
}
_HANDSHAKE = ("auth.test", "bots.info", "apps.connections.open")
_NO_FILE = "该入口暂不支持文件，请在网页上传"


class _PrivateRequest(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return _SECRET_RE.search(record.getMessage()) is None


for _n in ("httpx", "httpcore.http11", "httpcore.http2", "httpcore.connection"):
    logging.getLogger(_n).addFilter(_PrivateRequest())
logging.getLogger("httpcore.proxy").addFilter(_PrivateRequest())


def _pt(text: str) -> dict[str, str]:
    return {"type": "plain_text", "text": text}


def _blocks(
    text: str, buttons: list[tuple[str, str]], links: list[tuple[str, str]] | None
) -> list[dict[str, Any]]:
    res: list[dict[str, Any]] = [{"type": "section", "text": _pt(text)}]
    rows = [("im_action", "value", buttons[:3]), ("im_link", "url", (links or [])[:5])]
    for pfx, key, items in rows:
        if items:
            els = [
                {"type": "button", "action_id": f"{pfx}_{i}", "text": _pt(lb), key: val}
                for i, (lb, val) in enumerate(items)
            ]
            res.append({"type": "actions", "elements": els})
    return res


def _str(val: object) -> str | None:
    return val if isinstance(val, str) and val else None


class Slack:
    platform: ClassVar[Platform] = "slack"
    bot_user_id: str | None = None
    bot_id: str | None = None
    team_id: str | None = None
    app_id: str | None = None

    def __init__(self, org_id: UUID, credentials: dict[str, str]) -> None:
        self.org_id, self.credentials = org_id, credentials
        url = "https://slack.com/api/"
        self.client = httpx.AsyncClient(
            base_url=url, timeout=10, follow_redirects=False
        )
        self.socket: ClientConnection | None = None
        self.reader: asyncio.Task[None] | None = None
        self.events: asyncio.Queue[Event | ImError] = asyncio.Queue(maxsize=128)
        self._space = asyncio.Event()
        self._put_timeout = 1.0
        self._err: ImError | None = None
        self._closed = False

    async def close(self) -> None:
        self._closed = True
        if self.reader is not None:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
            self.reader = None
        if self.socket is not None:
            await self.socket.close()
            self.socket = None
        await self.client.aclose()

    async def _api(
        self, path: str, *, method: str = "POST", app: bool = False, **kw: Any
    ) -> dict[str, Any]:
        token = self.credentials.get("app_token" if app else "bot_token", "")
        if not token:
            raise ImError("credentials")
        if self.client.is_closed:
            raise ImError("network", retryable=True)
        retry = path in _HANDSHAKE
        try:
            hdrs = {"Authorization": f"Bearer {token}"}
            res = await self.client.request(method, path, headers=hdrs, **kw)
            if (t := asyncio.current_task()) is not None and t.cancelling():
                raise asyncio.CancelledError
            if res.status_code != 200:
                c, rf = _STATUS_ERR.get(res.status_code, ("unavailable", True))
                raise ImError(c, retryable=rf)
            data = res.json()
            if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
                raise ImError("invalid_response", retryable=retry)
            if not data["ok"]:
                err = _str(data.get("error"))
                if err and err in _ERR_MAP:
                    raise ImError(_ERR_MAP[err][0], retryable=_ERR_MAP[err][1])
                if err and not retry and err in _RCPT_ERRS:
                    raise ImError("recipient_unavailable")
                raise ImError("invalid_response", retryable=retry)
            return data
        except httpx.TimeoutException:
            raise ImError("timeout", retryable=True) from None
        except httpx.HTTPError:
            raise ImError("network", retryable=True) from None
        except ValueError, TypeError:
            raise ImError("invalid_response", retryable=retry) from None

    async def _open_ws(self) -> tuple[ClientConnection, str]:
        url = (await self._api("apps.connections.open", app=True)).get("url")
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise ImError("invalid_response", retryable=True)
        ws: ClientConnection | None = None
        try:
            ws_log = logging.Logger("s", level=logging.CRITICAL)
            ws = await connect(url, logger=ws_log, open_timeout=5)
            f = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if isinstance(f, dict) and f.get("type") == "disconnect":
                raise ImError("network", retryable=True)
            ci = f.get("connection_info") if isinstance(f, dict) else None
            aid = _str(ci.get("app_id")) if isinstance(ci, dict) else None
            if not isinstance(f, dict) or f.get("type") != "hello" or not aid:
                raise ImError("invalid_response", retryable=True)
            return ws, aid
        except BaseException as err:
            if ws is not None:
                await ws.close()
            if isinstance(err, ImError):
                raise
            if isinstance(err, TimeoutError):
                raise ImError("timeout", retryable=True) from None
            if isinstance(err, WebSocketException | OSError):
                raise ImError("network", retryable=True) from None
            if isinstance(err, ValueError | TypeError):
                raise ImError("invalid_response", retryable=True) from None
            raise

    async def test_connection(self) -> str:
        auth = await self._api("auth.test")
        if auth.get("is_enterprise_install") is True:
            raise ImError("credentials")
        tid, uid = _str(auth.get("team_id")), _str(auth.get("user_id"))
        bid = _str(auth.get("bot_id"))
        if not tid or not uid or not bid:
            raise ImError("invalid_response", retryable=True)
        bot = (await self._api("bots.info", method="GET", params={"bot": bid})).get(
            "bot"
        )
        if isinstance(bot, dict) and bot.get("deleted") is True:
            raise ImError("credentials")
        bot_app = _str(bot.get("app_id")) if isinstance(bot, dict) else None
        if not bot_app:
            raise ImError("invalid_response", retryable=True)
        ws, sock_app = await self._open_ws()
        await ws.close()
        if sock_app != bot_app:
            raise ImError("credentials")
        self.team_id, self.bot_id = tid, bid
        self.bot_user_id, self.app_id = uid, bot_app
        return f"{tid}:{bid}"

    def _valid_id(self, kind: str, pl: dict[str, Any]) -> bool:
        if not self.app_id or not self.team_id or pl.get("api_app_id") != self.app_id:
            return False
        if kind != "events_api":
            return _str((pl.get("team") or {}).get("id")) == self.team_id
        if pl.get("team_id") != self.team_id:
            return False
        if "authorizations" in pl:
            auths = pl["authorizations"]
            return isinstance(auths, list) and any(
                isinstance(a, dict) and a.get("team_id") == self.team_id for a in auths
            )
        return True

    def _parse(self, frame: dict[str, Any], env_id: str | None) -> Event | None:
        kind, pl = frame.get("type"), frame.get("payload")
        if kind == "interactive" and isinstance(pl, str):
            pl = json.loads(pl)
        if not isinstance(pl, dict) or kind not in ("events_api", "interactive"):
            return None
        if not self._valid_id(kind, pl):
            logger.warning("Slack frame identity mismatch: type=%s", kind)
            return None
        if kind == "events_api":
            ev = pl.get("event")
            if not isinstance(ev, dict) or ev.get("type") != "message":
                return None
            uid = _str(ev.get("user"))
            ch, sub = _str(ev.get("channel")), ev.get("subtype")
            if ev.get("bot_id") or (self.bot_user_id and uid == self.bot_user_id):
                return None
            files = bool(ev.get("files")) or sub == "file_share"
            if sub and sub != "file_share":
                return None
            rid = pl.get("event_id") or ev.get("client_msg_id") or ev.get("ts")
            eid, txt = _str(rid) or env_id, None if files else ev.get("text")
            if not uid or not ch or not eid or (not files and not isinstance(txt, str)):
                return None
            err = _NO_FILE if files else None
            im = ev.get("channel_type") == "im"
            return Event(
                self.org_id, "slack", eid, uid, ch, im, txt, attachment_error=err
            )
        if pl.get("type") != "block_actions":
            return None
        user = _str((pl.get("user") or {}).get("id"))
        ch = _str((pl.get("channel") or {}).get("id"))
        ts = _str((pl.get("message") or {}).get("ts"))
        acts = pl.get("actions")
        act = acts[0] if isinstance(acts, list) and acts else {}
        tok = _str(act.get("value")) if isinstance(act, dict) else None
        ats = _str(act.get("action_ts")) if isinstance(act, dict) else None
        eid = f"action:{ts}:{ats}" if ats else env_id
        if not user or not ch or not ts or not tok or not eid:
            return None
        cb = env_id or eid
        return Event(
            self.org_id,
            "slack",
            eid,
            user,
            ch,
            False,
            callback_id=cb,
            token=tok,
            message_id=ts,
        )

    async def _wait_space(self) -> None:
        while self.events.full():
            self._space.clear()
            if not self.events.full():
                return
            await asyncio.wait_for(self._space.wait(), self._put_timeout)

    async def _read(self) -> None:
        assert self.socket is not None
        graceful = False
        try:
            async for raw in self.socket:
                try:
                    frame = json.loads(raw)
                except ValueError, TypeError:
                    continue
                if not isinstance(frame, dict):
                    continue
                env_id = _str(frame.get("envelope_id"))
                ev = None
                try:
                    ev = self._parse(frame, env_id)
                except ValueError, KeyError, TypeError, AttributeError:
                    pass
                if ev is not None and self.events.full():
                    try:
                        await self._wait_space()
                    except TimeoutError:
                        graceful = True
                        raise asyncio.QueueFull
                if env_id:
                    await self.socket.send(json.dumps({"envelope_id": env_id}))
                if frame.get("type") == "disconnect":
                    graceful = True
                    break
                if ev is not None:
                    self.events.put_nowait(ev)
        except WebSocketException, OSError, asyncio.QueueFull:
            pass
        finally:
            ws, self.socket = self.socket, None
            if not self._closed:
                err = ImError("network", retryable=True, drain=graceful)
                self._err = err
                if not self.events.full():
                    self.events.put_nowait(err)
            if ws is not None:
                with suppress(WebSocketException, OSError):
                    await ws.close()

    async def poll(self) -> AsyncIterator[Event]:
        if self._closed:
            raise ImError("network", retryable=True)
        if self.socket is None and self._err is None and self.events.empty():
            ws, sock_app = await self._open_ws()
            if not self.app_id or sock_app != self.app_id:
                await ws.close()
                raise ImError("credentials")
            self.socket, self.reader = ws, asyncio.create_task(self._read())
        deadline = asyncio.get_running_loop().time() + 20
        while (rem := deadline - asyncio.get_running_loop().time()) > 0:
            if self.events.empty() and self._err is not None:
                err, self._err = self._err, None
                raise err
            try:
                item = await asyncio.wait_for(self.events.get(), rem)
            except TimeoutError:
                return
            self._space.set()
            if isinstance(item, ImError):
                self._err = None
                raise item
            if item.callback_id is not None:
                try:
                    p = {"channel": item.external_chat_id}
                    info = await self._api("conversations.info", method="GET", params=p)
                except ImError as err:
                    logger.warning("Slack channel check failed: code=%s", err.code)
                    continue
                ch = info.get("channel")
                is_im = isinstance(ch, dict) and ch.get("is_im") is True
                item = replace(item, private=is_im)
            yield item
            return

    async def send_text(self, external_chat_id: str, text: str) -> None:
        for i in range(0, len(text), 3000):
            body = {"channel": external_chat_id, "text": text[i : i + 3000]}
            await self._api("chat.postMessage", json=body)

    async def render(
        self,
        external_chat_id: str,
        text: str,
        buttons: list[tuple[str, str]],
        *,
        links: list[tuple[str, str]] | None = None,
    ) -> str:
        fb, ch = tr("内容较长，请在网页查看完整内容并操作。"), external_chat_id
        body, bs, ls = (fb, [], None) if len(text) > 3000 else (text, buttons, links)
        pl = {"channel": ch, "text": body, "blocks": _blocks(body, bs, ls)}
        if len(json.dumps(pl, ensure_ascii=False).encode()) > 10 * 1024:
            pl = {"channel": ch, "text": fb, "blocks": _blocks(fb, [], None)}
        ts = _str((await self._api("chat.postMessage", json=pl)).get("ts"))
        if not ts:
            raise ImError("invalid_response")
        return ts

    async def answer_callback(self, callback_id: str) -> None:
        pass

    async def clear_buttons(self, external_chat_id: str, message_id: str) -> None:
        n = tr("已处理，请查看后续消息。")
        blks = _blocks(n, [], None)
        pl = {"channel": external_chat_id, "ts": message_id, "text": n, "blocks": blks}
        await self._api("chat.update", json=pl)
