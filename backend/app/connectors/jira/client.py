import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, Self

import httpx
from pydantic import BaseModel, Field

from app.connectors.jira.text import adf_to_text, wiki_to_text
from app.core.secrets import decrypt_secret
from app.domains.source.models import SourceConnection
from app.domains.source.schemas import JiraConfig, JiraProject

MAX_INSPECT_PROJECTS = 50
MAX_INSPECT_USERS = 200
MAX_INSPECT_REQUESTS = 40
MAX_INSPECT_SECONDS = 25.0
MAX_INSPECT_BYTES = 256 * 1024
_CAP_ITEMS = 50
_CAP_LABELS = 100
_CAP_PAGES = 5

_PROJECT_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]{0,49}")
_ROLE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_INSPECT_ALLOWED_RE = re.compile(
    r"^(?:project(?:/search|/[A-Z][A-Z0-9_]{0,49}/(?:components|role(?:/[A-Za-z0-9_-]{1,64})?))?"
    r"|issuetype|label|jql/autocompletedata/suggestions|users/search|user/search|groups/picker|group/member)$"
)
_LIST_METADATA_PATHS = frozenset(
    {"project", "issuetype", "users/search", "user/search", "label", "projectCategory"}
)

NETWORK_MESSAGE = (
    "平台服务器连不上这个地址。接 Jira Cloud 需要服务器能访问外网；"
    "接 Data Center 需要和 Jira 在同一内网。也可以改用 CSV 导入工作记录。"
)


class SourceAuthError(Exception):
    pass


class SourceUnreachable(Exception):
    pass


class RetryableSourceError(Exception):
    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class _EndpointUnavailable(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__()
        self.status_code = status_code


class JiraPerson(BaseModel):
    role: Literal["assignee", "reporter"]
    id: str
    display_name: str | None = None
    email: str | None = None


class JiraIssue(BaseModel):
    key: str
    url: str
    summary: str
    issue_type: str | None = None
    status: str | None = None
    status_category: str | None = None
    created: datetime
    updated: datetime
    resolved: datetime | None = None
    labels: list[str] = []
    components: list[str] = []
    description: str = ""
    people: list[JiraPerson] = []


class JiraPage(BaseModel):
    issues: list[JiraIssue]
    next_cursor: str | None = None


class JiraCapabilityConfig(BaseModel):
    projects: list[dict[str, Any]] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    issue_types: list[dict[str, Any]] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    coverage: dict[str, str] = Field(default_factory=dict)
    truncated: bool = False


class JiraOrgStructure(BaseModel):
    groups: list[dict[str, Any]] = Field(default_factory=list)
    project_roles: list[dict[str, Any]] = Field(default_factory=list)
    members: list[dict[str, Any]] = Field(default_factory=list)
    missing_email_members: list[dict[str, str]] = Field(default_factory=list)
    coverage: dict[str, str] = Field(default_factory=dict)
    truncated: bool = False


class _InspectBudget:
    def __init__(self, cov: dict[str, str]) -> None:
        self.left = MAX_INSPECT_REQUESTS
        self.deadline = time.monotonic() + MAX_INSPECT_SECONDS
        self.cov, self.truncated = cov, False

    def partial(self, sec: str, status: str = "partial") -> None:
        self.truncated = True
        self.cov[sec] = status

    def exhausted(self, sec: str | None = None) -> bool:
        if self.left > 0 and time.monotonic() < self.deadline:
            return False
        self.partial(sec) if sec else setattr(self, "truncated", True)
        return True

    def dicts(
        self,
        data: dict[str, Any] | None,
        key: str,
        limit: int,
        sec: str,
        *,
        page: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        if data is None:
            self.partial(sec)
            return [], True
        rows = data.get(key) or []
        if not isinstance(rows, list):
            raise SourceUnreachable("Jira 返回的数据格式不正确")
        tot = data.get("total")
        over = page and (
            data.get("isLast") is False or (isinstance(tot, int) and tot > limit)
        )
        if t := len(rows) > limit or over:
            self.partial(sec)
        return [r for r in rows[:limit] if isinstance(r, dict)], t


def _txt(v: Any, n: int = 200) -> str:
    return str(v or "")[:n]


def _valid_project_key(raw: Any) -> str | None:
    key = str(raw or "").strip()
    return key if _PROJECT_KEY_RE.fullmatch(key) else None


def _allows_list_json(path: str) -> bool:
    return path in _LIST_METADATA_PATHS or bool(
        re.fullmatch(r"project/[A-Z][A-Z0-9_]{0,49}/components", path)
    )


def _user_aliases(user: dict[str, Any], *, v3: bool) -> list[str]:
    order = ("accountId", "key", "name") if v3 else ("key", "name", "accountId")
    return [v for k in order if (v := _txt(user.get(k)).strip())]


def _json_bytes(obj: dict[str, Any]) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _missing_refs(members: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {"account_id": m["account_id"], "display_name": m["display_name"]}
        for m in members
        if m["email"] is None
    ]


def _trim_bytes(payload: dict[str, Any], trim_keys: tuple[str, ...]) -> None:
    while _json_bytes(payload) > MAX_INSPECT_BYTES:
        for k in trim_keys:
            if payload[k]:
                payload[k].pop()
                payload["truncated"] = True
                if k in payload["coverage"]:
                    payload["coverage"][k] = "partial"
                if k == "members" and "missing_email_members" in payload:
                    payload["missing_email_members"] = _missing_refs(payload["members"])
                break
        else:
            break


class JiraClient:
    version: str

    def __init__(
        self, config: JiraConfig, secret: str, http: httpx.Client | None
    ) -> None:
        self.config = config
        self._owns_http = http is None
        self._http = http if http is not None else httpx.Client()
        self._auth = (
            (config.username or "", secret) if config.auth_type != "pat" else None
        )
        self._headers = (
            {"Authorization": f"Bearer {secret}"} if self._auth is None else {}
        )

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        allow_404: bool = False,
        allow_403: bool = False,
        timeout: tuple[float, float, float, float] | float | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        try:
            response = self._http.request(
                method,
                f"{self.config.base_url}/rest/api/{self.version}/{path}",
                auth=self._auth,
                headers=self._headers,
                follow_redirects=False,
                timeout=(10, 30, 30, 30) if timeout is None else timeout,
                **kwargs,
            )
        except httpx.TimeoutException:
            if timeout is not None:
                raise
            raise RetryableSourceError(NETWORK_MESSAGE) from None
        except httpx.RequestError as error:
            message = (
                "站点的 HTTPS 证书无法验证"
                if "certificate verify failed" in str(error).lower().replace("_", " ")
                else NETWORK_MESSAGE
            )
            raise SourceUnreachable(message) from None
        except httpx.HTTPError:
            raise SourceUnreachable("Jira 请求失败，请检查地址和配置") from None
        if response.status_code == 401:
            raise SourceAuthError("账号或令牌不正确")
        if response.status_code == 403:
            if allow_403:
                raise _EndpointUnavailable(403)
            raise SourceAuthError("账号没有浏览或搜索 issue 的权限")
        if response.status_code in (404, 410):
            if allow_404:
                raise _EndpointUnavailable(response.status_code)
            raise SourceUnreachable("地址不对，或者 Jira 类型选错了")
        if response.status_code == 429 or response.status_code >= 500:
            retry = response.headers.get("Retry-After", "")
            raise RetryableSourceError(
                "Jira 暂时不可用，请稍后重试", int(retry) if retry.isdigit() else None
            )
        if not response.is_success:
            raise SourceUnreachable("Jira 请求失败，请检查地址和配置")
        try:
            data = response.json()
            if isinstance(data, dict):
                return data
            if isinstance(data, list) and _allows_list_json(path):
                return {"values": data}
        except ValueError:
            pass
        raise SourceUnreachable("Jira 返回的数据格式不正确")

    def current_account(self) -> str:
        data = self._request("GET", "myself")
        return str(data.get("displayName") or data.get("name") or "")

    def projects(self) -> list[JiraProject]:
        data = self._request(
            "GET",
            "project/search" if self.version == "3" else "project",
            params={"maxResults": 100} if self.version == "3" else {},
        )
        try:
            return [JiraProject.model_validate(row) for row in data["values"][:100]]
        except ValueError, KeyError, TypeError:
            raise SourceUnreachable("Jira 返回的项目格式不正确") from None

    def _inspect_call(
        self,
        path: str,
        b: _InspectBudget,
        sec: str,
        *,
        optional: bool = False,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, int | None]:
        if not _INSPECT_ALLOWED_RE.fullmatch(path):
            raise SourceUnreachable("Jira 请求路径不受支持")
        is_first = b.left == MAX_INSPECT_REQUESTS
        rem = b.deadline - time.monotonic()
        if b.left <= 0 or rem <= 0:
            b.partial(sec)
            return None, None
        b.left -= 1
        try:
            return (
                self._request(
                    "GET",
                    path,
                    allow_404=optional,
                    allow_403=optional,
                    timeout=(min(10.0, rem), rem, rem, rem),
                    params=params,
                ),
                None,
            )
        except _EndpointUnavailable as err:
            return None, err.status_code
        except httpx.TimeoutException:
            if not is_first or time.monotonic() >= b.deadline:
                b.partial(sec)
                return None, None
            raise RetryableSourceError(NETWORK_MESSAGE) from None

    def _inspect_get(
        self,
        path: str,
        b: _InspectBudget,
        sec: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        return self._inspect_call(path, b, sec, optional=False, params=params)[0]

    def _inspect_optional(
        self,
        path: str,
        b: _InspectBudget,
        sec: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, int | None]:
        return self._inspect_call(path, b, sec, optional=True, params=params)

    def _fetch_projects_raw(self, b: _InspectBudget, sec: str) -> list[dict[str, Any]]:
        v3 = self.version == "3"
        params = {"expand": "description,lead"} | (
            {"maxResults": str(MAX_INSPECT_PROJECTS)} if v3 else {}
        )
        data = self._inspect_get(
            "project/search" if v3 else "project", b, sec, params=params
        )
        rows, _ = b.dicts(data, "values", MAX_INSPECT_PROJECTS, sec, page=True)
        if self.config.project_keys:
            allow = {k.upper() for k in self.config.project_keys}
            rows = [r for r in rows if str(r.get("key") or "").upper() in allow]
        return rows[:MAX_INSPECT_PROJECTS]

    def _human_user(
        self, user: Any, on_reject: Callable[[list[str]], None] | None = None
    ) -> tuple[str, str, str | None, list[str]] | None:
        if not isinstance(user, dict):
            return None
        aliases = list(dict.fromkeys(_user_aliases(user, v3=self.version == "3")))
        if (
            user.get("active") is False
            or user.get("deleted") is True
            or user.get("accountType") not in (None, "atlassian")
        ):
            if on_reject is not None:
                on_reject(aliases)
            return None
        if not aliases:
            return None
        raw_mail = user.get("emailAddress")
        mail = (raw_mail if isinstance(raw_mail, str) else "").strip()[:320] or None
        uid = aliases[0]
        return uid, str(user.get("displayName") or uid).strip()[:200], mail, aliases

    def _lead(self, obj: dict[str, Any]) -> str | None:
        u = self._human_user(obj.get("lead"))
        return u[1] if u else None

    def inspect_capability_config(self) -> JiraCapabilityConfig:
        b = _InspectBudget(
            {"projects": "complete", "issue_types": "complete", "labels": "complete"}
        )
        raw_projects = self._fetch_projects_raw(b, "projects")
        try:
            # Fetch tenant-wide issue types and labels first so large project lists never starve them.
            it_rows, _ = b.dicts(
                self._inspect_get("issuetype", b, "issue_types"),
                "values",
                _CAP_ITEMS,
                "issue_types",
            )
            issue_types: list[dict[str, Any]] = []
            seen_types: set[tuple[str, bool]] = set()
            for r in it_rows:
                name, sub = _txt(r.get("name")), bool(r.get("subtask", False))
                if name and (name, sub) not in seen_types:
                    seen_types.add((name, sub))
                    issue_types.append(
                        {
                            "name": name,
                            "description": _txt(r.get("description"), 200),
                            "subtask": sub,
                        }
                    )
            labels = self._inspect_labels(b)

            projects: list[dict[str, Any]] = []
            categories: list[str] = []
            for row in raw_projects:
                if (key := _valid_project_key(row.get("key"))) is None:
                    b.partial("projects")
                    continue
                if (
                    b.exhausted("projects")
                    or _json_bytes({"p": projects}) >= MAX_INSPECT_BYTES
                ):
                    b.partial("projects")
                    break
                raw_cat = (row.get("projectCategory") or {}).get("name")
                cat = str(raw_cat).strip()[:200] if raw_cat else None
                if cat and cat not in categories:
                    categories.append(cat)
                c_raw, c_unavail = self._inspect_optional(
                    f"project/{key}/components", b, "projects"
                )
                if c_unavail is not None:
                    b.partial("projects")
                    comps: list[dict[str, Any]] = []
                else:
                    comps, _ = b.dicts(c_raw, "values", 30, "projects")
                c_list = [
                    {
                        "name": _txt(c["name"]),
                        "description": _txt(c.get("description"), 200),
                        "lead": self._lead(c),
                    }
                    for c in comps
                    if c.get("name")
                ]
                p_name, pd = (
                    _txt(row.get("name") or key),
                    _txt(row.get("description"), 200),
                )
                projects.append(
                    {
                        "key": key,
                        "name": p_name,
                        "category": cat,
                        "description": pd,
                        "lead": self._lead(row),
                        "components": c_list,
                    }
                )

            payload: dict[str, Any] = {
                "projects": projects,
                "categories": categories,
                "issue_types": issue_types,
                "labels": labels,
                "coverage": b.cov,
                "truncated": b.truncated,
            }
            _trim_bytes(payload, ("projects", "labels", "issue_types"))
            return JiraCapabilityConfig(**payload)
        except AttributeError, ValueError, KeyError, TypeError:
            raise SourceUnreachable("Jira 返回的数据格式不正确") from None

    def _inspect_labels(self, b: _InspectBudget) -> list[str]:
        v3 = self.version == "3"
        path = "label" if v3 else "jql/autocompletedata/suggestions"
        params = (
            {"maxResults": _CAP_LABELS}
            if v3
            else {"fieldName": "labels", "fieldValue": ""}
        )
        res, unavail = self._inspect_optional(path, b, "labels", params=params)
        if unavail is not None:
            b.partial("labels", "unavailable")
            return []
        if res is None:
            return []
        key = "values" if v3 else "results"
        if key not in res:
            b.partial("labels", "unavailable")
            return []
        vals = res[key] or []
        if not isinstance(vals, list):
            raise SourceUnreachable("Jira 返回的数据格式不正确")
        if not v3 or len(vals) > _CAP_LABELS or res.get("isLast") is False:
            b.partial("labels")
        items = vals if v3 else [x.get("value") for x in vals if isinstance(x, dict)]
        out: list[str] = []
        for x in items[:_CAP_LABELS]:
            if isinstance(x, str) and (s := x.strip()[:100]) and s not in out:
                out.append(s)
        return out

    def _inspect_users(self, b: _InspectBudget, reg: Any, rejected: set[str]) -> None:
        v3 = self.version == "3"
        path = "users/search" if v3 else "user/search"
        seen, start_at, page_size = set[str](), 0, 100
        for _ in range(_CAP_PAGES):
            p: dict[str, Any] = {"startAt": start_at, "maxResults": page_size}
            if not v3:
                p |= {
                    "username": ".",
                    "includeActive": "true",
                    "includeInactive": "false",
                }
            resp = self._inspect_get(path, b, "members", params=p)
            if resp is None:
                return
            rows = resp.get("values")
            if not isinstance(rows, list):
                raise SourceUnreachable("Jira 返回的数据格式不正确")
            if not rows:
                return
            fresh = False
            for row in rows:
                if not isinstance(row, dict):
                    continue
                aliases = _user_aliases(row, v3=v3)
                rid = aliases[0] if aliases else ""
                if rid and rid in seen:
                    continue
                if rid:
                    seen.add(rid)
                    fresh = True
                if (
                    not reg(row)
                    and (u := self._human_user(row))
                    and not any(a in rejected for a in u[3])
                ):
                    return
            if not fresh or len(rows) < page_size:
                return
            start_at += len(rows)
        b.partial("members")

    def inspect_org_structure(self) -> JiraOrgStructure:
        v3 = self.version == "3"
        b = _InspectBudget(
            {"members": "complete", "groups": "complete", "project_roles": "complete"}
        )
        if not v3:
            b.partial("members")
        raw_projects = self._fetch_projects_raw(b, "project_roles")
        members_by_id: dict[str, dict[str, Any]] = {}
        alias_to_uid: dict[str, str] = {}
        rejected: set[str] = set()

        def reject_and_evict(aliases: list[str]) -> None:
            rejected.update(aliases)
            victims = {alias_to_uid[a] for a in aliases if a in alias_to_uid}
            for v_uid in victims:
                members_by_id.pop(v_uid, None)
                for k_alias, target in list(alias_to_uid.items()):
                    if target == v_uid:
                        rejected.add(k_alias)
                        alias_to_uid.pop(k_alias, None)

        def reg(
            row: Any, *, from_group: bool = False, group: str | None = None
        ) -> str | None:
            parsed = self._human_user(row, reject_and_evict)
            if not parsed or any(a in rejected for a in parsed[3]):
                return None
            uid, name, email, aliases = parsed
            known = next((alias_to_uid[a] for a in aliases if a in alias_to_uid), None)
            if known is not None and known in members_by_id:
                uid = known
                m = members_by_id[uid]
                if m["email"] is None and email is not None:
                    m["email"] = email
            else:
                if from_group and not (
                    row.get("active") is True
                    and (row.get("accountType") == "atlassian" if v3 else True)
                ):
                    b.partial("members")
                    b.partial("groups")
                    return None
                if len(members_by_id) >= MAX_INSPECT_USERS:
                    b.partial("members")
                    return None
                m = members_by_id[uid] = {
                    "account_id": uid,
                    "display_name": name,
                    "email": email,
                    "groups": [],
                    "project_roles": [],
                }
            for a in aliases:
                alias_to_uid.setdefault(a, uid)
            if group and group not in m["groups"]:
                m["groups"].append(group)
            return uid

        def resolve_ref(ref: Any, *, role: str) -> dict[str, str] | None:
            parsed = self._human_user(ref, reject_and_evict)
            if not parsed or any(a in rejected for a in parsed[3]):
                return None
            uid = next((alias_to_uid[a] for a in parsed[3] if a in alias_to_uid), None)
            if uid is None or uid not in members_by_id:
                b.partial("members")
                return None
            m = members_by_id[uid]
            if role not in m["project_roles"]:
                m["project_roles"].append(role)
            return {"account_id": uid, "display_name": m["display_name"]}

        try:
            self._inspect_users(b, reg, rejected)
            picker, picker_unavail = self._inspect_optional(
                "groups/picker",
                b,
                "groups",
                params={"maxResults": _CAP_ITEMS},
            )
            if picker_unavail is not None:
                b.partial("groups", "unavailable")
                raw_groups: list[dict[str, Any]] = []
            else:
                raw_groups, _ = b.dicts(
                    picker, "groups", _CAP_ITEMS, "groups", page=True
                )
            groups: list[dict[str, Any]] = []
            groups_ok = False
            groups_failed = False
            for idx, grp in enumerate(raw_groups):
                if not (gn := str(grp.get("name") or "").strip()[:200]):
                    continue
                gid = grp.get("groupId") if v3 else None
                gk = "groupId" if gid else "groupname"
                gm_d, gm_unavail = self._inspect_optional(
                    "group/member",
                    b,
                    "groups",
                    params={"maxResults": _CAP_ITEMS, gk: gid or gn},
                )
                if gm_unavail is not None:
                    groups_failed = True
                    groups.append({"name": gn, "members": [], "truncated": True})
                    if gm_unavail == 403:
                        for rest_grp in raw_groups[idx + 1 :]:
                            if r_gn := str(rest_grp.get("name") or "").strip()[:200]:
                                groups.append(
                                    {"name": r_gn, "members": [], "truncated": True}
                                )
                        break
                    continue
                if gm_d is None:
                    break
                groups_ok = True
                gm_rows, g_t = b.dicts(gm_d, "values", _CAP_ITEMS, "groups", page=True)
                gm = [
                    {"account_id": u, "display_name": members_by_id[u]["display_name"]}
                    for r in gm_rows
                    if (u := reg(r, from_group=True, group=gn))
                ]
                groups.append({"name": gn, "members": gm, "truncated": g_t})
            if groups_failed:
                b.partial(
                    "groups",
                    "partial"
                    if groups_ok or groups or b.cov["groups"] == "partial"
                    else "unavailable",
                )

            project_roles: list[dict[str, Any]] = []
            skip_role = "atlassian-addons-project-access"
            roles_ok = False
            roles_failed = False
            for proj in raw_projects:
                if (key := _valid_project_key(proj.get("key"))) is None:
                    b.partial("project_roles")
                    continue
                if (
                    b.exhausted("project_roles")
                    or _json_bytes({"g": groups, "r": project_roles})
                    >= MAX_INSPECT_BYTES
                ):
                    b.partial("project_roles")
                    break
                lead_ref = resolve_ref(proj.get("lead"), role=f"{key}:project_lead")
                rmap, rmap_unavail = self._inspect_optional(
                    f"project/{key}/role", b, "project_roles"
                )
                pr = {"project_key": key, "project_name": _txt(proj.get("name") or key)}
                if rmap_unavail is not None:
                    roles_failed = True
                    project_roles.append(pr | {"lead": lead_ref, "roles": []})
                    continue
                if rmap is None:
                    project_roles.append(pr | {"lead": lead_ref, "roles": []})
                    break
                filtered = [(rn, ru) for rn, ru in rmap.items() if rn != skip_role]
                if len(filtered) > 20:
                    b.partial("project_roles")
                if not filtered:
                    roles_ok = True
                role_entries = []
                for rn, r_url in filtered[:20]:
                    rid = str(r_url).rstrip("/").rsplit("/", 1)[-1]
                    if not _ROLE_ID_RE.fullmatch(rid):
                        continue
                    dt, dt_unavail = self._inspect_optional(
                        f"project/{key}/role/{rid}", b, "project_roles"
                    )
                    if dt_unavail is not None:
                        roles_failed = True
                        continue
                    if dt is None:
                        break
                    roles_ok = True
                    actors, _ = b.dicts(dt, "actors", _CAP_ITEMS, "project_roles")
                    ru, rg, cr = [], [], _txt(dt.get("name") or rn)
                    for a in actors:
                        ag = (a.get("actorGroup") or {}).get("name")
                        if (
                            "actorGroup" in a
                            or a.get("type") == "atlassian-group-role-actor"
                        ):
                            if (
                                ag_n := _txt(ag or a.get("name")).strip()
                            ) and ag_n not in rg:
                                rg.append(ag_n)
                            continue
                        au = a.get("actorUser")
                        merged = {**a, **au} if isinstance(au, dict) else a
                        if u_ref := resolve_ref(merged, role=f"{key}:{cr}"):
                            ru.append(u_ref)
                    role_entries.append({"name": cr, "users": ru, "groups": rg})
                project_roles.append(pr | {"lead": lead_ref, "roles": role_entries})
            if roles_failed:
                b.partial(
                    "project_roles",
                    "partial"
                    if roles_ok or b.cov["project_roles"] == "partial"
                    else "unavailable",
                )

            keep = set(members_by_id)
            for g in groups:
                g["members"] = [m for m in g["members"] if m["account_id"] in keep]
            for p in project_roles:
                if p["lead"] and p["lead"]["account_id"] not in keep:
                    p["lead"] = None
                for e in p["roles"]:
                    e["users"] = [u for u in e["users"] if u["account_id"] in keep]

            payload: dict[str, Any] = {
                "groups": groups,
                "project_roles": project_roles,
                "members": (members := list(members_by_id.values())),
                "missing_email_members": _missing_refs(members),
                "coverage": b.cov,
                "truncated": b.truncated,
            }
            _trim_bytes(payload, ("project_roles", "groups", "members"))
            return JiraOrgStructure(**payload)
        except AttributeError, ValueError, KeyError, TypeError:
            raise SourceUnreachable("Jira 返回的数据格式不正确") from None

    def search(
        self, since: datetime, cursor: str | None, page_size: int = 100
    ) -> JiraPage:
        fields = [
            "summary",
            "issuetype",
            "status",
            "assignee",
            "reporter",
            "created",
            "updated",
            "resolutiondate",
            "labels",
            "components",
        ]
        if self.config.include_description:
            fields.append("description")
        jql = f'updated >= "{since.astimezone(UTC):%Y-%m-%d %H:%M}" ORDER BY updated ASC, key ASC'
        if self.config.project_keys:
            keys = ",".join(f'"{key}"' for key in self.config.project_keys)
            jql = f"project in ({keys}) AND {jql}"
        data, next_cursor = self._search(jql, fields, cursor, page_size)
        try:
            return JiraPage(
                issues=[self._normalize(issue) for issue in data["issues"]],
                next_cursor=next_cursor,
            )
        except ValueError, KeyError, TypeError:
            raise SourceUnreachable("Jira 返回的数据格式不正确") from None

    def _search(
        self, jql: str, fields: list[str], cursor: str | None, page_size: int
    ) -> tuple[dict[str, Any], str | None]:
        raise NotImplementedError

    def _normalize(self, issue: dict[str, Any]) -> JiraIssue:
        fields = issue["fields"]
        people = []
        for role in ("assignee", "reporter"):
            user = fields.get(role)
            if not user:
                continue
            identifier = (
                user.get("accountId")
                if self.version == "3"
                else user.get("key") or user.get("name")
            )
            if identifier:
                people.append(
                    JiraPerson(
                        role=role,
                        id=identifier,
                        display_name=user.get("displayName"),
                        email=user.get("emailAddress"),
                    )
                )
        description = ""
        if self.config.include_description:
            description = (
                adf_to_text(fields.get("description"))
                if self.version == "3"
                else wiki_to_text(fields.get("description"))
            ).removesuffix("\n")[:4000]
        return JiraIssue(
            key=issue["key"],
            url=f"{self.config.base_url}/browse/{issue['key']}",
            summary=fields["summary"],
            issue_type=(fields.get("issuetype") or {}).get("name"),
            status=(fields.get("status") or {}).get("name"),
            status_category=(
                (fields.get("status") or {}).get("statusCategory") or {}
            ).get("key"),
            created=fields["created"],
            updated=fields["updated"],
            resolved=fields.get("resolutiondate"),
            labels=fields.get("labels") or [],
            components=[c["name"] for c in fields.get("components") or []],
            description=description,
            people=people,
        )


class CloudJiraClient(JiraClient):
    version = "3"

    def _search(
        self, jql: str, fields: list[str], cursor: str | None, page_size: int
    ) -> tuple[dict[str, Any], str | None]:
        body: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": page_size}
        if cursor is not None:
            body["nextPageToken"] = cursor
        data = self._request("POST", "search/jql", json=body)
        return data, None if data.get("isLast") else data.get("nextPageToken")


class DataCenterJiraClient(JiraClient):
    version = "2"

    def _search(
        self, jql: str, fields: list[str], cursor: str | None, page_size: int
    ) -> tuple[dict[str, Any], str | None]:
        start = int(cursor or 0)
        data = self._request(
            "GET",
            "search",
            params={
                "jql": jql,
                "fields": ",".join(fields),
                "maxResults": page_size,
                "startAt": start,
            },
        )
        try:
            end = start + len(data["issues"])
            return data, str(end) if end < data["total"] and end > start else None
        except KeyError, TypeError:
            raise SourceUnreachable("Jira 返回的数据格式不正确") from None


def jira_client_for(
    connection: SourceConnection, http: httpx.Client | None = None
) -> JiraClient:
    if not connection.secret_ciphertext:
        raise SourceUnreachable("请先保存 Jira 凭据")
    config = JiraConfig.model_validate(connection.config)
    client = CloudJiraClient if config.deployment == "cloud" else DataCenterJiraClient
    return client(config, decrypt_secret(connection.secret_ciphertext), http)
