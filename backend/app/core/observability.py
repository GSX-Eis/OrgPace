from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import sentry_sdk

from app.core.config import settings

if TYPE_CHECKING:
    from sentry_sdk._types import Breadcrumb, BreadcrumbHint, Event, Hint

_REDACTED = "[Filtered]"
_PRIVATE_ID = r"(?:corp_?id|(?:open_?)?user_?id)"
_SENSITIVE = re.compile(
    rf"(?:token|secret|password|api[_-]?key|authorization|cookie|credentials?)$|^{_PRIVATE_ID}$",
    re.IGNORECASE,
)
_TELEGRAM = re.compile(r"/bot\d+(?::|%3a)[^/\s?#\"']+", re.IGNORECASE)
_FEISHU_ID = re.compile(
    r"(/(?:im/v1/(?:messages|chats)|contact/v3/users)/)[^/\s?#\"']+"
)
_FEISHU_RESOURCE = re.compile(r"(/im/v1/messages/[^/\s?#\"']+/resources/)[^/\s?#\"']+")
_SLACK_FILE = re.compile(
    r"(https?://(?:files\.slack\.com|(?:[\w-]+\.)+slack-edge\.com|(?:[\w-]+\.)+slack\.com)(?::\d+)?(?:/|(?=[?#]))"
    r"|https?://slack\.com(?::\d+)?/files-)[^\s\"'<>}]+",
    re.IGNORECASE,
)
_SLACK_FILE_HOST = re.compile(
    r"https?://(?:files\.slack\.com|(?:[\w-]+\.)+slack-edge\.com|(?:[\w-]+\.)+slack\.com)(?::\d+)?(?=[/?#]|$)"
    r"|https?://slack\.com(?::\d+)?/files-",
    re.IGNORECASE,
)
_SLACK_USERS_INFO = re.compile(
    r"https?://slack\.com(?::\d+)?/api/users\.info(?=[/?#]|$)", re.IGNORECASE
)
_SLACK_USER_IN_URL = re.compile(
    r"(https?://slack\.com(?::\d+)?/api/users\.info\?[^\s#\"'<>}]*\buser=)([^&\s#\"'<>}]+)",
    re.IGNORECASE,
)
_SLACK_USERS_FRAG = re.compile(
    r"(https?://slack\.com(?::\d+)?/api/users\.info[^\s#\"'<>}]*)#[^\s\"'<>}]+",
    re.IGNORECASE,
)
_SLACK_USER_QUERY = re.compile(r"(^|&)user=[^&\s]+", re.IGNORECASE)
_SLACK_TOKEN = re.compile(r"\bx(?:app|ox[abpe])-[A-Za-z0-9._-]+", re.IGNORECASE)
_URL_KEYS = ("url", "http.url", "url.full")
_QUERY_KEYS = ("http.query", "query_string")
_FRAG_KEYS = ("http.fragment", "fragment")
_TEXT_SECRET = re.compile(
    rf"(?i)\b([\w.-]*(?:token|secret|password|api[_-]?key)|{_PRIVATE_ID})([\"']?\s*[:=]\s*[\"']?)([^&\s,;\"'<>}}]+)"
)
_AUTH = re.compile(
    r"(?i)\b((?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?)(?:(?:bearer|basic)\s+)?[^&\s,;\"'<>}]+"
)


def _sensitive(key: object) -> bool:
    return isinstance(key, str) and _SENSITIVE.search(key) is not None


def _scrub_slack_url(raw: str) -> str:
    try:
        p = urlsplit(raw)
    except ValueError:
        return _REDACTED
    host = p.netloc.rsplit("@", 1)[-1]
    pfx = "files-" if (p.hostname or "").lower() == "slack.com" else ""
    return f"{p.scheme}://{host}/{pfx}{_REDACTED}"


def _scrub_slack_desc(raw: str) -> str:
    m = _SLACK_FILE_HOST.search(raw)
    if not m:
        return _REDACTED
    return f"{_redact(raw[: m.start()])}{_scrub_slack_url(raw[m.start() :])}"


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        target = " ".join(
            v for k in (*_URL_KEYS, "description") if isinstance(v := value.get(k), str)
        )
        slack_file = bool(_SLACK_FILE_HOST.search(target))
        slack_users = bool(_SLACK_USERS_INFO.search(target))
        for key, item in value.items():
            if _sensitive(key) or (
                slack_file and key in (*_QUERY_KEYS, *_FRAG_KEYS) and item
            ):
                value[key] = _REDACTED
            elif (
                slack_file
                and key in _URL_KEYS
                and isinstance(item, str)
                and _SLACK_FILE_HOST.search(item)
            ):
                value[key] = _scrub_slack_url(item)
            elif (
                slack_file
                and key == "description"
                and isinstance(item, str)
                and _SLACK_FILE_HOST.search(item)
            ):
                value[key] = _scrub_slack_desc(item)
            elif slack_users and key in _FRAG_KEYS and item:
                value[key] = _REDACTED
            elif slack_users and key in _QUERY_KEYS and isinstance(item, str):
                value[key] = _redact(
                    _SLACK_USER_QUERY.sub(r"\1user=" + _REDACTED, item)
                )
            else:
                value[key] = _redact(item)
    elif isinstance(value, (list, tuple)):
        # Headers and query parameters may be represented as name/value pairs.
        if len(value) == 2 and _sensitive(value[0]):
            return [value[0], _REDACTED]
        return [_redact(item) for item in value]
    elif isinstance(value, str):
        value = _TELEGRAM.sub(f"/bot{_REDACTED}", value)
        value = _FEISHU_ID.sub(r"\1" + _REDACTED, value)
        value = _FEISHU_RESOURCE.sub(r"\1" + _REDACTED, value)
        value = _SLACK_FILE.sub(r"\1" + _REDACTED, value)
        value = _SLACK_USER_IN_URL.sub(r"\1" + _REDACTED, value)
        value = _SLACK_USERS_FRAG.sub(r"\1#" + _REDACTED, value)
        value = _SLACK_TOKEN.sub(_REDACTED, value)
        value = _TEXT_SECRET.sub(r"\1\2" + _REDACTED, value)
        return _AUTH.sub(r"\1" + _REDACTED, value)
    return value


def before_breadcrumb(crumb: Breadcrumb, _hint: BreadcrumbHint) -> Breadcrumb:
    _redact(crumb)
    return crumb


def before_send(event: Event, _hint: Hint) -> Event:
    _redact(event)
    return event


def before_send_transaction(event: Event, hint: Hint) -> Event:
    return before_send(event, hint)


def init_observability() -> None:
    logging.basicConfig(level=logging.INFO)
    if settings.SENTRY_DSN and settings.FASTAPI_ENV != "development":
        sentry_sdk.init(
            dsn=str(settings.SENTRY_DSN),
            traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
            before_breadcrumb=before_breadcrumb,
            before_send=before_send,
            before_send_transaction=before_send_transaction,
            include_local_variables=False,
            max_request_body_size="never",
            send_default_pii=False,
            trace_propagation_targets=[],
        )
