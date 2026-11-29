import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit
from uuid import UUID

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from app.domains.bot.attachments import MIME, AttachmentError, size_limit
from app.domains.im.adapters.base import Attachment, Event, ImError
from app.domains.im.schemas import Platform
from app.i18n import tr

logger = logging.getLogger(__name__)
_private_http: ContextVar[bool] = ContextVar("slack_private_http", default=False)
_SECRET_RE = re.compile(
    r"xapp-|xoxb-|apps\.connections\.open|files\.slack\.com|slack-edge\.com"
)
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MIME_EXT = {
    **{mime: ext for ext, mime in MIME.items() if ext != "jpeg"},
    "image/jpeg": "jpg",
}
_IMG_MAGIC = (
    ("png", lambda d: d.startswith(b"\x89PNG\r\n\x1a\n")),
    ("jpg", lambda d: d.startswith(b"\xff\xd8\xff")),
    ("gif", lambda d: d[:6] in (b"GIF87a", b"GIF89a")),
    ("webp", lambda d: d[:4] == b"RIFF" and d[8:12] == b"WEBP"),
)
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
_FILE_ERR = "无法读取文件，请稍后重试"
_FILE_PERM_ERR = "无法读取文件，请让管理员在 Slack 应用中开通文件权限"
_SIZE_ERR = "文件超出限制：图片不超过 5 MB，文件不超过 10 MB"


class _PrivateRequest(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return (
            not _private_http.get() and _SECRET_RE.search(record.getMessage()) is None
        )


for _n in ("httpx", "httpcore.http11", "httpcore.http2", "httpcore.connection"):
    logging.getLogger(_n).addFilter(_PrivateRequest())
logging.getLogger("httpcore.proxy").addFilter(_PrivateRequest())


_SLACK_ESCAPE_TRANS = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})
_SLACK_UNESCAPE_RE = re.compile(r"&(amp|lt|gt);")
_SLACK_UNESCAPE_MAP = {"amp": "&", "lt": "<", "gt": ">"}


def _escape_slack_text(text: str) -> str:
    return text.translate(_SLACK_ESCAPE_TRANS)


def _unescape_slack_text(text: str) -> str:
    return _SLACK_UNESCAPE_RE.sub(lambda m: _SLACK_UNESCAPE_MAP[m.group(1)], text)


def _pt(text: str) -> dict[str, str]:
    return {"type": "plain_text", "text": text}


def _msg_payload(channel: str, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "channel": channel,
        "text": _escape_slack_text(text),
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        **extra,
    }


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


def _file_url(file_info: dict[str, Any]) -> str | None:
    return _str(file_info.get("url_private_download")) or _str(
        file_info.get("url_private")
    )


@dataclass(frozen=True)
class _PendingFile:
    event: Event
    file_info: dict[str, Any]


def _valid_slack_host(host: str, *, allow_cdn: bool) -> bool:
    if not host or len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    labels = host.split(".")
    if any(not _LABEL_RE.fullmatch(label) for label in labels):
        return False
    suffixes = (".slack.com", ".slack-edge.com") if allow_cdn else (".slack.com",)
    return len(labels) >= 3 and any(host.endswith(sfx) for sfx in suffixes)


def _validate_slack_url(raw_url: str, *, allow_cdn: bool) -> str:
    if (
        not raw_url
        or any(ch.isspace() or ord(ch) < 32 for ch in raw_url)
        or "\\" in raw_url
    ):
        raise AttachmentError(_FILE_ERR)
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError:
        raise AttachmentError(_FILE_ERR) from None
    if (
        parsed.scheme.lower() != "https"
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or (port is not None and port != 443)
    ):
        raise AttachmentError(_FILE_ERR)
    host = (parsed.hostname or "").lower()
    if not _valid_slack_host(host, allow_cdn=allow_cdn):
        raise AttachmentError(_FILE_ERR)
    return host


def _file_name(file_info: dict[str, Any]) -> str:
    name = _str(file_info.get("name")) or _str(file_info.get("title")) or ""
    if Path(name).suffix:
        return Path(name).name
    ftype = (_str(file_info.get("filetype")) or "").lower().lstrip(".")
    mtype = (_str(file_info.get("mimetype")) or "").lower().split(";", 1)[0].strip()
    ext = ftype if ftype in MIME else _MIME_EXT.get(mtype, "")
    return f"{Path(name).name or 'file'}.{ext}" if ext else Path(name).name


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
        self.file_client = httpx.AsyncClient(timeout=10, follow_redirects=False)
        self.socket: ClientConnection | None = None
        self.reader: asyncio.Task[None] | None = None
        self.events: asyncio.Queue[Event | _PendingFile | ImError] = asyncio.Queue(
            maxsize=128
        )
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
        await self.file_client.aclose()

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

    async def enterprise_email(self, external_user_id: str) -> str | None:
        if not external_user_id:
            return None
        private = _private_http.set(True)
        try:
            data = await self._api(
                "users.info", method="GET", params={"user": external_user_id}
            )
            user = data.get("user")
            if (
                not isinstance(user, dict)
                or user.get("deleted") is True
                or user.get("is_bot") is True
            ):
                return None
            profile = user.get("profile")
            email = profile.get("email") if isinstance(profile, dict) else None
            return (
                email
                if isinstance(email, str) and "@" in email and email.strip()
                else None
            )
        except ImError, KeyError, TypeError, AttributeError:
            return None
        finally:
            _private_http.reset(private)

    async def _download_attachment(self, file_info: dict[str, Any]) -> Attachment:
        url = _file_url(file_info)
        if not url:
            raise AttachmentError(_FILE_ERR)
        current_host = _validate_slack_url(url, allow_cdn=False)
        filename = _file_name(file_info)
        limit = size_limit(filename)
        meta_size = file_info.get("size")
        if (
            isinstance(meta_size, int)
            and not isinstance(meta_size, bool)
            and meta_size > limit
        ):
            raise AttachmentError(_SIZE_ERR)
        token = self.credentials.get("bot_token", "")
        if not token:
            raise AttachmentError(_FILE_PERM_ERR)
        current_url, send_auth = url, True
        data = bytearray()
        private = _private_http.set(True)
        try:
            for hop in range(4):
                hdrs = {"Authorization": f"Bearer {token}"} if send_auth else {}
                async with self.file_client.stream(
                    "GET", current_url, headers=hdrs
                ) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        loc = response.headers.get("location")
                        if hop >= 3 or not loc:
                            raise AttachmentError(_FILE_ERR)
                        next_url = urljoin(current_url, loc)
                        next_host = _validate_slack_url(next_url, allow_cdn=True)
                        # Strip Bot Token before following cross-host CDN redirects.
                        send_auth = send_auth and (next_host == current_host)
                        current_url, current_host = next_url, next_host
                        continue
                    if response.status_code in (401, 403):
                        raise AttachmentError(_FILE_PERM_ERR)
                    if response.status_code != 200:
                        raise AttachmentError(_FILE_ERR)
                    ctype = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )
                    if ctype in ("text/html", "application/xhtml+xml"):
                        raise AttachmentError(_FILE_PERM_ERR)
                    content_length = response.headers.get("content-length")
                    if content_length is not None and int(content_length) > limit:
                        raise AttachmentError(_SIZE_ERR)
                    async for chunk in response.aiter_bytes(64 * 1024):
                        if len(data) + len(chunk) > limit:
                            raise AttachmentError(_SIZE_ERR)
                        data.extend(chunk)
                    break
        except httpx.HTTPError, ValueError:
            raise AttachmentError(_FILE_ERR) from None
        finally:
            _private_http.reset(private)
        ext = Path(filename).suffix.lower().lstrip(".")
        if MIME[ext].startswith("image/"):
            detected = next((fmt for fmt, check in _IMG_MAGIC if check(data)), None)
            if detected is None:
                raise AttachmentError("不支持的附件类型")
            if ext != detected and not (ext == "jpeg" and detected == "jpg"):
                filename = f"{Path(filename).stem}.{detected}"
            return Attachment("image", filename, bytes(data))
        return Attachment("file", filename, bytes(data))

    async def _resolve_file(self, pending: _PendingFile) -> Event:
        try:
            att = await self._download_attachment(pending.file_info)
            return replace(pending.event, attachment=att)
        except AttachmentError as err:
            return replace(pending.event, attachment_error=str(err.detail))
        except ImError:
            return replace(pending.event, attachment_error=_FILE_ERR)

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

    def _parse(
        self, frame: dict[str, Any], env_id: str | None
    ) -> Event | _PendingFile | None:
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
            raw_files = ev.get("files")
            raw_txt = ev.get("text")
            has_file = sub == "file_share" or (
                isinstance(raw_files, list)
                and (len(raw_files) > 0 or not _str(raw_txt))
            )
            if sub and sub != "file_share":
                return None
            rid = pl.get("event_id") or ev.get("client_msg_id") or ev.get("ts")
            eid = _str(rid) or env_id
            txt = _str(raw_txt) if has_file else raw_txt
            if (
                not uid
                or not ch
                or not eid
                or (not has_file and not isinstance(txt, str))
            ):
                return None
            if isinstance(txt, str):
                txt = _unescape_slack_text(txt)
            im = ev.get("channel_type") == "im"
            base = Event(self.org_id, "slack", eid, uid, ch, im, txt)
            if not has_file:
                return base
            if not im:
                return replace(base, attachment_error="请私聊我")
            file_item = (
                next(
                    (
                        f
                        for f in raw_files
                        if isinstance(f, dict) and _file_url(f) is not None
                    ),
                    None,
                )
                if isinstance(raw_files, list)
                else None
            )
            if file_item is None:
                return replace(base, attachment_error=_FILE_ERR)
            return _PendingFile(base, file_item)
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
                        break
                if env_id:
                    await self.socket.send(json.dumps({"envelope_id": env_id}))
                if frame.get("type") == "disconnect":
                    break
                if ev is not None:
                    self.events.put_nowait(ev)
        except WebSocketException, OSError, asyncio.QueueFull:
            pass
        finally:
            ws, self.socket = self.socket, None
            if not self._closed:
                # Drain already-ACKed queued events before reconnecting on any non-close disconnect.
                err = ImError("network", retryable=True, drain=True)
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
            if isinstance(item, _PendingFile):
                item = await self._resolve_file(item)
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
            body = _msg_payload(external_chat_id, text[i : i + 3000])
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
        pl = _msg_payload(ch, body, blocks=_blocks(body, bs, ls))
        if len(json.dumps(pl, ensure_ascii=False).encode()) > 10 * 1024:
            pl = _msg_payload(ch, fb, blocks=_blocks(fb, [], None))
        ts = _str((await self._api("chat.postMessage", json=pl)).get("ts"))
        if not ts:
            raise ImError("invalid_response")
        return ts

    async def answer_callback(self, callback_id: str) -> None:
        pass

    async def clear_buttons(self, external_chat_id: str, message_id: str) -> None:
        n = tr("已处理，请查看后续消息。")
        pl = _msg_payload(
            external_chat_id, n, ts=message_id, blocks=_blocks(n, [], None)
        )
        await self._api("chat.update", json=pl)
