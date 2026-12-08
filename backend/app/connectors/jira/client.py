import re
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
_CAP_ITEMS = 50
_CAP_LABELS = 100
_CAP_PAGES = 5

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
    truncated: bool = False


class JiraOrgStructure(BaseModel):
    groups: list[dict[str, Any]] = Field(default_factory=list)
    project_roles: list[dict[str, Any]] = Field(default_factory=list)
    members: list[dict[str, Any]] = Field(default_factory=list)
    missing_email_members: list[dict[str, str]] = Field(default_factory=list)
    truncated: bool = False


def _txt(v: Any, n: int = 200) -> str:
    return str(v or "")[:n]


def _allows_list_json(path: str) -> bool:
    return path in _LIST_METADATA_PATHS or bool(
        re.fullmatch(r"project/[^/]+/components", path)
    )


def _ref(parsed: tuple[str, str, str | None]) -> dict[str, str]:
    return {"account_id": parsed[0], "display_name": parsed[1]}


def _bounded_dicts(
    data: dict[str, Any], key: str, limit: int, *, check_last: bool = False
) -> tuple[list[dict[str, Any]], bool]:
    rows = data.get(key) or []
    if not isinstance(rows, list):
        raise SourceUnreachable("Jira 返回的数据格式不正确")
    truncated = len(rows) > limit or (check_last and data.get("isLast") is False)
    return [row for row in rows[:limit] if isinstance(row, dict)], truncated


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
        self, method: str, path: str, *, allow_404: bool = False, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            response = self._http.request(
                method,
                f"{self.config.base_url}/rest/api/{self.version}/{path}",
                auth=self._auth,
                headers=self._headers,
                follow_redirects=False,
                timeout=(10, 30, 30, 30),
                **kwargs,
            )
        except httpx.TimeoutException:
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
        if response.status_code in (401, 403):
            raise SourceAuthError(
                "账号或令牌不正确"
                if response.status_code == 401
                else "账号没有浏览或搜索 issue 的权限"
            )
        if response.status_code in (404, 410):
            if allow_404:
                return {}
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

    def _fetch_projects_raw(self) -> tuple[list[dict[str, Any]], bool]:
        v3 = self.version == "3"
        path = "project/search" if v3 else "project"
        params = {"expand": "description,lead"}
        if v3:
            params["maxResults"] = str(MAX_INSPECT_PROJECTS)
        data = self._request("GET", path, params=params)
        raw = data.get("values")
        if not isinstance(raw, list):
            raise SourceUnreachable("Jira 返回的项目格式不正确")
        tot, lim = data.get("total"), MAX_INSPECT_PROJECTS
        truncated = len(raw) > lim or (v3 and data.get("isLast") is False)
        truncated = truncated or (isinstance(tot, int) and tot > lim)
        rows = [row for row in raw if isinstance(row, dict)]
        if self.config.project_keys:
            allowed = {k.upper() for k in self.config.project_keys}
            rows = [r for r in rows if str(r.get("key") or "").upper() in allowed]
        return rows[:lim], truncated

    def _human_user(self, user: Any) -> tuple[str, str, str | None] | None:
        if not isinstance(user, dict) or user.get("active") is False:
            return None
        if user.get("deleted") is True or user.get("accountType") not in (
            None,
            "atlassian",
        ):
            return None
        v3 = self.version == "3"
        uid = user.get("accountId") if v3 else (user.get("key") or user.get("name"))
        if not uid:
            return None
        raw_mail = user.get("emailAddress")
        mail = (raw_mail if isinstance(raw_mail, str) else "").strip()[:320] or None
        return str(uid)[:200], str(user.get("displayName") or uid).strip()[:200], mail

    def _lead(self, obj: dict[str, Any]) -> str | None:
        u = self._human_user(obj.get("lead"))
        return u[1] if u else None

    def inspect_capability_config(self) -> JiraCapabilityConfig:
        raw_projects, truncated = self._fetch_projects_raw()
        try:
            projects, categories = [], []
            for row in raw_projects:
                key = str(row["key"])[:50]
                raw_cat = (row.get("projectCategory") or {}).get("name")
                cat = str(raw_cat).strip()[:200] if raw_cat else None
                if cat and cat not in categories:
                    categories.append(cat)
                c_raw = self._request(
                    "GET", f"project/{key}/components", allow_404=True
                )
                comps, c_t = _bounded_dicts(c_raw, "values", 30)
                truncated = truncated or c_t
                c_list = []
                for c in comps:
                    if cn := _txt(c.get("name")):
                        cd, cl = _txt(c.get("description"), 300), self._lead(c)
                        c_list.append({"name": cn, "description": cd, "lead": cl})
                p_name = _txt(row.get("name") or key)
                pd = _txt(row.get("description"), 300)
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
            it_raw = self._request("GET", "issuetype")
            it_rows, it_trunc = _bounded_dicts(it_raw, "values", _CAP_ITEMS)
            truncated = truncated or it_trunc
            issue_types: list[dict[str, Any]] = []
            seen_types: set[tuple[str, bool]] = set()
            for r in it_rows:
                name, sub = _txt(r.get("name")), bool(r.get("subtask", False))
                if name and (name, sub) not in seen_types:
                    seen_types.add((name, sub))
                    d = _txt(r.get("description"), 300)
                    issue_types.append({"name": name, "description": d, "subtask": sub})
            lbl_p = {"maxResults": _CAP_LABELS} if self.version == "3" else {}
            lbl = self._request("GET", "label", allow_404=True, params=lbl_p)
            lbl_vals = lbl.get("values") or []
            if not isinstance(lbl_vals, list):
                raise SourceUnreachable("Jira 返回的数据格式不正确")
            lbl_last = self.version == "3" and lbl.get("isLast") is False
            lbl_t = len(lbl_vals) > _CAP_LABELS or lbl_last
            labels: list[str] = []
            for x in lbl_vals[:_CAP_LABELS]:
                if isinstance(x, str) and (s := x.strip()[:100]) and s not in labels:
                    labels.append(s)
            return JiraCapabilityConfig(
                projects=projects,
                categories=categories,
                issue_types=issue_types,
                labels=labels,
                truncated=truncated or lbl_t,
            )
        except ValueError, KeyError, TypeError:
            raise SourceUnreachable("Jira 返回的数据格式不正确") from None

    def _inspect_users(self, add_member: Any) -> bool:
        user_path = "users/search" if self.version == "3" else "user/search"
        seen_ids: set[str] = set()
        start_at, page_size = 0, 100
        for _ in range(_CAP_PAGES):
            params: dict[str, Any] = {"startAt": start_at, "maxResults": page_size}
            if self.version == "2":
                params["username"] = "."
            page_rows = self._request("GET", user_path, params=params).get("values")
            if not isinstance(page_rows, list):
                raise SourceUnreachable("Jira 返回的数据格式不正确")
            if not page_rows:
                return False
            new_in_page = False
            for row in page_rows:
                if not isinstance(row, dict):
                    continue
                raw_id = row.get("accountId") or row.get("key") or row.get("name") or ""
                rid = str(raw_id)
                if rid and rid in seen_ids:
                    continue
                if rid:
                    seen_ids.add(rid)
                    new_in_page = True
                if (parsed := self._human_user(row)) and not add_member(parsed):
                    return True
            if not new_in_page or len(page_rows) < page_size:
                return False
            start_at += len(page_rows)
        return True

    def inspect_org_structure(self) -> JiraOrgStructure:
        raw_projects, truncated = self._fetch_projects_raw()
        members_by_id: dict[str, dict[str, Any]] = {}

        def add_member(
            parsed: tuple[str, str, str | None],
            *,
            group: str | None = None,
            role: str | None = None,
        ) -> bool:
            nonlocal truncated
            uid, name, email = parsed
            member = members_by_id.get(uid)
            if member is None:
                if len(members_by_id) >= MAX_INSPECT_USERS:
                    truncated = True
                    return False
                m: dict[str, Any] = {"account_id": uid, "display_name": name}
                member = members_by_id[uid] = m | {
                    "email": email,
                    "groups": [],
                    "project_roles": [],
                }
            elif member["email"] is None and email is not None:
                member["email"] = email
            if group and group not in member["groups"]:
                member["groups"].append(group)
            if role and role not in member["project_roles"]:
                member["project_roles"].append(role)
            return True

        try:
            if self._inspect_users(add_member):
                truncated = True
            p_p = {"maxResults": _CAP_ITEMS}
            picker = self._request("GET", "groups/picker", allow_404=True, params=p_p)
            raw_groups, grp_trunc = _bounded_dicts(picker, "groups", _CAP_ITEMS)
            tot = picker.get("total")
            over_tot = isinstance(tot, int) and tot > _CAP_ITEMS
            truncated = truncated or grp_trunc or over_tot
            groups = []
            for grp in raw_groups:
                if not (gn := str(grp.get("name") or "").strip()[:200]):
                    continue
                gid = grp.get("groupId") if self.version == "3" else None
                gk = "groupId" if gid else "groupname"
                gm_d = self._request(
                    "GET",
                    "group/member",
                    allow_404=True,
                    params={"maxResults": _CAP_ITEMS, gk: gid or gn},
                )
                ck = self.version == "3"
                gm_rows, g_t = _bounded_dicts(gm_d, "values", _CAP_ITEMS, check_last=ck)
                truncated = truncated or g_t
                g_members = []
                for gm_row in gm_rows:
                    if parsed := self._human_user(gm_row):
                        g_members.append(_ref(parsed))
                        add_member(parsed, group=gn)
                groups.append({"name": gn, "members": g_members, "truncated": g_t})

            project_roles = []
            skip_role = "atlassian-addons-project-access"
            for proj in raw_projects:
                key = str(proj["key"])[:50]
                p_name = _txt(proj.get("name") or key)
                lead_ref = None
                if lead := self._human_user(proj.get("lead")):
                    lead_ref = _ref(lead)
                    add_member(lead, role=f"{key}:project_lead")
                rmap = self._request("GET", f"project/{key}/role", allow_404=True)
                filtered = [(rn, ru) for rn, ru in rmap.items() if rn != skip_role]
                truncated = truncated or len(filtered) > 20
                role_entries = []
                for rn, r_url in filtered[:20]:
                    rid = str(r_url).rstrip("/").rsplit("/", 1)[-1]
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", rid):
                        continue
                    dt = self._request(
                        "GET", f"project/{key}/role/{rid}", allow_404=True
                    )
                    actors, act_t = _bounded_dicts(dt, "actors", _CAP_ITEMS)
                    truncated = truncated or act_t
                    ru, rg, cr = [], [], _txt(dt.get("name") or rn)
                    for a in actors:
                        ag = (a.get("actorGroup") or {}).get("name")
                        if (
                            "actorGroup" in a
                            or a.get("type") == "atlassian-group-role-actor"
                        ):
                            ag_n = _txt(ag or a.get("name")).strip()
                            if ag_n and ag_n not in rg:
                                rg.append(ag_n)
                            continue
                        au = a.get("actorUser")
                        merged = {**a, **au} if isinstance(au, dict) else a
                        if parsed := self._human_user(merged):
                            ru.append(_ref(parsed))
                            add_member(parsed, role=f"{key}:{cr}")
                    role_entries.append({"name": cr, "users": ru, "groups": rg})
                pr = {"project_key": key, "project_name": p_name}
                project_roles.append(pr | {"lead": lead_ref, "roles": role_entries})

            members = list(members_by_id.values())
            miss_k = ("account_id", "display_name")
            missing = [{k: m[k] for k in miss_k} for m in members if m["email"] is None]
            return JiraOrgStructure(
                groups=groups,
                project_roles=project_roles,
                members=members,
                missing_email_members=missing,
                truncated=truncated,
            )
        except ValueError, KeyError, TypeError:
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
