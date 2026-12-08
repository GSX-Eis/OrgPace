import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.connectors.jira import client as jira_client_mod
from app.connectors.jira.client import (
    MAX_INSPECT_BYTES,
    MAX_INSPECT_REQUESTS,
    CloudJiraClient,
    DataCenterJiraClient,
    RetryableSourceError,
    SourceAuthError,
    SourceUnreachable,
)
from app.connectors.jira.mock import create_mock_app
from app.domains.source.schemas import JiraConfig

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
CLOUD = {"Authorization": "Basic amlyYS1hZG1pbkBleGFtcGxlLmNvbTptb2NrLWNsb3VkLXRva2Vu"}
DC = {"Authorization": "Bearer mock-dc-pat"}


@pytest.fixture
def jira(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for key in ("EMAIL", "API_TOKEN", "PAT", "USERNAME", "PASSWORD"):
        monkeypatch.delenv("MOCK_JIRA_" + key, raising=False)
    shutil.copytree(EXAMPLES, tmp_path / "examples")
    return TestClient(create_mock_app(tmp_path / "examples"))


@pytest.mark.parametrize("version,headers", [("3", CLOUD), ("2", DC)])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_pagination(
    jira: TestClient, version: str, headers: dict[str, str], method: str
) -> None:
    path = f"/demo-org/rest/api/{version}/search" + ("/jql" if version == "3" else "")
    params: dict[str, Any] = {"maxResults": 10}
    rows = []
    while True:
        response = jira.request(
            method,
            path,
            headers=headers,
            **({"params": params} if method == "GET" else {"json": params}),
        )
        assert response.status_code == 200
        page = response.json()
        rows.extend(page["issues"])
        if version == "3":
            assert "total" not in page
            if page["isLast"]:
                assert "nextPageToken" not in page
                break
            params["nextPageToken"] = page["nextPageToken"]
        else:
            assert page["startAt"] == len(rows) - len(page["issues"])
            assert page["maxResults"] == 10 and page["total"] == 37
            if len(rows) == page["total"]:
                break
            params["startAt"] = len(rows)
    assert len(rows) == len({row["key"] for row in rows}) == 37
    assert rows == sorted(rows, key=lambda row: (row["fields"]["updated"], row["key"]))
    page = jira.get(path, headers=headers, params={"maxResults": 200}).json()
    assert len(page["issues"]) == 37
    if version == "2":
        assert page["maxResults"] == 100


def test_formats_and_users(jira: TestClient) -> None:
    cloud = jira.get("/demo-org/rest/api/3/search/jql", headers=CLOUD).json()["issues"]
    dc = jira.get("/demo-org/rest/api/2/search", headers=DC).json()["issues"]
    assert [row["key"] for row in cloud] == [row["key"] for row in dc]
    assert cloud[0]["id"].isdigit() and "/rest/api/3/issue/" in cloud[0]["self"]
    for c, d in zip(cloud, dc, strict=True):
        assert c["fields"]["description"]["type"] == "doc"
        assert c["fields"]["description"]["version"] == 1
        assert isinstance(d["fields"]["description"], str)
        for role in ("assignee", "reporter"):
            user = c["fields"][role]
            other = d["fields"][role]
            assert "accountId" not in other and "key" not in user
            assert other["key"].startswith("JIRAUSER")
            assert other["key"] != user["accountId"]
            assert other["displayName"] == user["displayName"]
    user = next(
        row["fields"]["assignee"]
        for row in cloud
        if row["fields"]["assignee"]["accountId"] == "demo-jira-01"
    )
    assert user == {
        "accountId": "demo-jira-01",
        "displayName": "林澈",
        "emailAddress": "employee01@demo.example.com",
        "active": True,
        "self": "https://mock.example.com/rest/api/3/user?accountId=demo-jira-01",
        "accountType": "atlassian",
        "timeZone": "Asia/Shanghai",
        "avatarUrls": {
            f"{size}x{size}": "https://mock.example.com/avatar"
            for size in (16, 24, 32, 48)
        },
    }
    assert all(row["fields"]["updated"].endswith(".000+0800") for row in cloud)


@pytest.mark.parametrize(
    "dataset,count", [("demo-org", 37), ("qingli-saas", 38), ("qiguang-aiot", 36)]
)
def test_datasets(jira: TestClient, dataset: str, count: int) -> None:
    response = jira.get(f"/{dataset}/rest/api/2/search", headers=DC)
    assert response.status_code == 200 and response.json()["total"] == count


@pytest.mark.parametrize(
    "method,fields",
    [
        ("GET", "summary,assignee"),
        ("POST", ["summary", "assignee"]),
        ("POST", "summary,assignee"),
        ("GET", ["summary", "assignee"]),
    ],
)
def test_fields(jira: TestClient, method: str, fields: Any) -> None:
    response = jira.request(
        method,
        "/demo-org/rest/api/3/search/jql",
        headers=CLOUD,
        **(
            {"params": {"fields": fields}}
            if method == "GET"
            else {"json": {"fields": fields}}
        ),
    )
    assert response.status_code == 200
    assert all(
        set(row["fields"]) == {"summary", "assignee"}
        for row in response.json()["issues"]
    )


def test_modified_dataset_and_timezone(tmp_path: Path) -> None:
    directory = tmp_path / "demo-org"
    shutil.copytree(EXAMPLES / "demo-org", directory)
    path = directory / "jira/issues.json"
    rows = json.loads(path.read_text())["issues"][:3]
    for row, date in zip(
        rows,
        [
            "2026-04-01T15:59:59.000+0000",
            "2026-04-01T16:00:00.000+0000",
            "2026-04-02T01:00:00.000+0800",
        ],
        strict=True,
    ):
        row["fields"]["updated"] = date
        row["fields"]["assignee"] = {
            "accountId": "outside-org",
            "displayName": "外部账号",
        }
        row["fields"]["description"] = "第一段\n\n第二段"
    rows[0]["fields"]["resolutiondate"] = None
    rows[0]["fields"].pop("updated")
    rows[0]["fields"]["created"] = "2026-04-01T15:59:59.000+0000"
    path.write_text(json.dumps({"issues": rows}))
    client = TestClient(create_mock_app(tmp_path))
    for date in ("2026-04-02 00:00", "2026/04/02 00:00", "2026-04-02"):
        page = client.get(
            "/demo-org/rest/api/3/search/jql",
            headers=CLOUD,
            params={
                "jql": f'project in (PLAT, OTHER) AND updated >= "{date}" ORDER BY updated ASC, key ASC'
            },
        ).json()
        assert [row["key"] for row in page["issues"]] == [
            rows[1]["key"],
            rows[2]["key"],
        ]
        assert page["issues"][0]["fields"]["assignee"] == {
            "accountId": "outside-org",
            "displayName": "外部账号",
            "active": True,
            "self": "https://mock.example.com/rest/api/3/user?accountId=outside-org",
            "accountType": "atlassian",
            "timeZone": "Asia/Shanghai",
            "avatarUrls": {
                f"{size}x{size}": "https://mock.example.com/avatar"
                for size in (16, 24, 32, 48)
            },
        }
        assert len(page["issues"][0]["fields"]["description"]["content"]) == 2
    for app in (client, TestClient(create_mock_app(tmp_path))):
        result = app.get(
            "/demo-org/rest/api/2/search",
            headers=DC,
            params={"jql": "project = PLAT ORDER BY updated ASC"},
        ).json()
        assert result["total"] == 3
        assert (
            result["issues"][0]["fields"]["assignee"]["key"]
            == client.get("/demo-org/rest/api/2/search", headers=DC).json()["issues"][
                0
            ]["fields"]["assignee"]["key"]
        )
    path.write_text('{"issues": []}')
    assert (
        len(
            client.get("/demo-org/rest/api/3/search/jql", headers=CLOUD).json()[
                "issues"
            ]
        )
        == 3
    )
    assert (
        TestClient(create_mock_app(tmp_path))
        .get("/demo-org/rest/api/2/search", headers=DC)
        .json()["total"]
        == 0
    )


@pytest.mark.parametrize(
    "jql",
    [
        "status = Done",
        "project = PLAT OR project = EDGE",
        'updated >= "2026-99-99"',
        'updated >= "2026/04/02"',
        "ORDER BY updated DESC",
        "ORDER BY updated ASC ORDER BY key ASC",
        "project in ()",
        "project = PLAT AND",
    ],
)
def test_invalid_jql(jira: TestClient, jql: str) -> None:
    response = jira.get(
        "/demo-org/rest/api/3/search/jql", headers=CLOUD, params={"jql": jql}
    )
    assert response.status_code == 400 and response.json()["errorMessages"]


@pytest.mark.parametrize(
    "params",
    [
        {"nextPageToken": "bad"},
        {"nextPageToken": "-1"},
        {"maxResults": 0},
        {"maxResults": "bad"},
        {"startAt": -1},
    ],
)
def test_invalid_params(jira: TestClient, params: dict[str, Any]) -> None:
    response = jira.get("/demo-org/rest/api/3/search/jql", headers=CLOUD, params=params)
    assert response.status_code == 400 and response.json()["errorMessages"]


def test_auth_errors_and_health(
    jira: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for path, headers in [
        ("3/myself", CLOUD),
        ("3/search/jql", CLOUD),
        ("2/myself", DC),
        ("2/search", DC),
    ]:
        assert (
            jira.get("/demo-org/rest/api/" + path, headers=headers).status_code == 200
        )
        for invalid in (
            {},
            {"Authorization": "Bearer wrong"},
            DC if path.startswith("3") else CLOUD,
        ):
            assert (
                jira.get("/demo-org/rest/api/" + path, headers=invalid).status_code
                == 401
            )
    assert (
        jira.get(
            "/demo-org/rest/api/2/myself", auth=("jira-admin", "mock-password")
        ).json()["name"]
        == "jira-admin"
    )
    assert jira.get("/unknown/rest/api/3/myself", headers=CLOUD).status_code == 404
    assert jira.get("/health").json() == {"status": "ok"}
    for method in ("GET", "POST"):
        assert (
            jira.request(
                method, "/demo-org/rest/api/3/search", headers=CLOUD
            ).status_code
            == 410
        )
    assert (
        jira.post(
            "/demo-org/rest/api/3/search/jql", headers=CLOUD, content="not json"
        ).status_code
        == 400
    )
    monkeypatch.setenv("MOCK_JIRA_API_TOKEN", "custom-token")
    custom = TestClient(create_mock_app(tmp_path / "examples"))
    assert custom.get("/demo-org/rest/api/3/myself", headers=CLOUD).status_code == 401
    assert (
        custom.get(
            "/demo-org/rest/api/3/myself",
            auth=("jira-admin@example.com", "custom-token"),
        ).status_code
        == 200
    )


def test_cloud_page_size_limit(tmp_path: Path) -> None:
    directory = tmp_path / "demo-org"
    shutil.copytree(EXAMPLES / "demo-org", directory)
    path = directory / "jira/issues.json"
    row = json.loads(path.read_text())["issues"][0]
    path.write_text(
        json.dumps({"issues": [dict(row, key=f"PLAT-{index}") for index in range(150)]})
    )
    client = TestClient(create_mock_app(tmp_path))
    page = client.get(
        "/demo-org/rest/api/3/search/jql", headers=CLOUD, params={"maxResults": 1000}
    ).json()
    assert len(page["issues"]) == 100 and page["isLast"] is False
    assert (
        len(
            client.get(
                "/demo-org/rest/api/3/search/jql",
                headers=CLOUD,
                params={"nextPageToken": page["nextPageToken"], "maxResults": 1000},
            ).json()["issues"]
        )
        == 50
    )


def _jira_client(
    dep: str, handler: Any, *, secret: str = "sk-jira-secret-canary"
) -> CloudJiraClient | DataCenterJiraClient:
    is_c = dep == "cloud"
    cfg = JiraConfig(
        deployment=dep,
        base_url="https://jira.example.test",  # type: ignore[arg-type]
        auth_type="api_token" if is_c else "pat",
        username="a@x.com" if is_c else None,
    )
    cls = CloudJiraClient if is_c else DataCenterJiraClient
    return cls(cfg, secret, httpx.Client(transport=httpx.MockTransport(handler)))


def _ok(data: Any) -> httpx.Response:
    return httpx.Response(200, json=data)


def _u(ver: str, uid: str, name: str, email: str | None, **ex: Any) -> dict[str, Any]:
    d = {"displayName": name, "active": True, **ex} | (
        {"accountId": uid, "accountType": ex.get("accountType", "atlassian")}
        if ver == "3"
        else {"key": uid, "name": uid}
    )
    return d if email is None else d | {"emailAddress": email}


def test_inspect_capability_and_org_parity() -> None:
    seen: list[str] = []
    out: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for dep, ver in [("cloud", "3"), ("data_center", "2")]:
        u1, u2 = _u(ver, "u1", "林澈", "lin@x.com"), _u(ver, "u2", "周岚", "")
        proj: dict[str, Any] = {
            "key": "PLAT",
            "name": "平台",
            "lead": u1,
            "projectCategory": {"name": "研发"},
        }
        users = [
            u1,
            u2,
            _u(ver, "u3", "赵宁", None),
            _u(ver, "b1", "Bot", "b@x.com", accountType="app"),
            _u(ver, "c1", "Guest", "g@x.com", accountType="customer"),
            _u(ver, "o1", "Off", "o@x.com", active=False),
        ]
        r_url = f"https://jira.example.test/rest/api/{ver}/project/PLAT/role"
        au: dict[str, Any] = {
            "type": "atlassian-user-role-actor",
            "displayName": "林澈",
        }
        au |= {"actorUser": {"accountId": "u1"}} if ver == "3" else {"name": "u1"}
        ag = {"type": "atlassian-group-role-actor", "actorGroup": {"name": "platform"}}
        roles = {"Dev": f"{r_url}/1", "atlassian-addons-project-access": f"{r_url}/2"}
        routes: dict[str, Any] = {
            "project/search": {"values": [proj], "isLast": True},
            "project": [proj],
            "project/PLAT/components": [{"name": "API网关", "lead": u1}],
            "issuetype": [{"name": "Task", "subtask": False}],
            "label": {"values": ["backend", "infra"], "isLast": True},
            "jql/autocompletedata/suggestions": {
                "results": [{"value": "backend"}, {"value": "infra"}]
            },
            "users/search": users,
            "user/search": users,
            "groups/picker": {"groups": [{"name": "platform", "groupId": "g1"}]},
            "group/member": {"values": [u1, u2], "isLast": True},
            "project/PLAT/role": roles,
            "project/PLAT/role/1": {
                "name": "Dev",
                "actors": [au, ag, {"accountId": "b1", "key": "b1"}],
            },
        }

        def handle(
            req: httpx.Request, v: str = ver, r: dict[str, Any] = routes
        ) -> httpx.Response:
            low = str(req.url).lower()
            seen.append(low)
            assert all(b not in low for b in ("comment", "worklog", "attachment"))
            return _ok(r[req.url.path.removeprefix(f"/rest/api/{v}/")])

        with _jira_client(dep, handle) as client:
            out[dep] = (
                client.inspect_capability_config().model_dump(),
                client.inspect_org_structure().model_dump(),
            )

    c_cap, c_org = out["cloud"]
    d_cap, d_org = out["data_center"]
    for k in ("projects", "categories", "issue_types", "labels"):
        assert c_cap[k] == d_cap[k]
    for k in ("groups", "project_roles", "members", "missing_email_members"):
        assert c_org[k] == d_org[k]
    assert not c_cap["truncated"] and c_cap["coverage"]["labels"] == "complete"
    assert d_cap["truncated"] and d_cap["coverage"]["labels"] == "partial"
    assert not c_org["truncated"] and c_org["coverage"]["members"] == "complete"
    assert d_org["truncated"] and d_org["coverage"]["members"] == "partial"
    assert [m["account_id"] for m in c_org["missing_email_members"]] == ["u2", "u3"]
    j = " ".join(seen)
    assert (
        "/rest/api/3/label" in j and "/rest/api/2/jql/autocompletedata/suggestions" in j
    )
    assert (
        "/rest/api/3/users/search" in j
        and "/rest/api/2/user/search" in j
        and "username=." in j
    )


def test_dc_group_truncation_and_role_identity_join() -> None:
    u = {
        "key": "JIRAUSER101",
        "name": "lin",
        "displayName": "Lin",
        "emailAddress": "lin@example.test",
        "active": True,
    }
    r1 = {
        "project": [],
        "user/search": [u],
        "groups/picker": {"groups": [{"name": "eng"}]},
        "group/member": {"values": [u], "total": 70, "isLast": False},
    }
    with _jira_client(
        "data_center", lambda r: _ok(r1[r.url.path.removeprefix("/rest/api/2/")])
    ) as cl:
        org = cl.inspect_org_structure()
    assert org.truncated is True and org.groups[0]["truncated"] is True

    act = [
        {"name": "lin", "displayName": "Lin", "type": "atlassian-user-role-actor"},
        {"name": "ghost", "type": "atlassian-user-role-actor"},
    ]
    r2 = {
        "project": [{"key": "P"}, {"key": "bad/../key"}],
        "user/search": [u],
        "groups/picker": {"groups": []},
        "project/P/role": {
            "Dev": "https://jira.example.test/rest/api/2/project/P/role/1"
        },
        "project/P/role/1": {"name": "Dev", "actors": act},
    }
    with _jira_client(
        "data_center", lambda r: _ok(r2[r.url.path.removeprefix("/rest/api/2/")])
    ) as cl:
        org2 = cl.inspect_org_structure()
    assert len(org2.members) == 1 and org2.members[0]["account_id"] == "JIRAUSER101"
    assert org2.members[0]["project_roles"] == ["P:Dev"]
    assert (
        org2.missing_email_members == [] and org2.coverage["project_roles"] == "partial"
    )


def test_inspect_budgets_unavailable_labels_and_masks_errors() -> None:
    reqs = 0

    def large(req: httpx.Request) -> httpx.Response:
        nonlocal reqs
        reqs += 1
        p = req.url.path.removeprefix("/rest/api/3/")
        if p == "project/search":
            return _ok(
                {
                    "values": [
                        {"key": f"P{i}", "name": f"P{i}", "description": "d" * 200}
                        for i in range(55)
                    ],
                    "isLast": False,
                }
            )
        if p.endswith("/components"):
            return _ok([{"name": f"C{j}", "description": "x" * 200} for j in range(15)])
        if p.endswith("/role"):
            return _ok(
                {"Dev": "https://jira.example.test/rest/api/3/project/P0/role/1"}
            )
        if "/role/" in p:
            return _ok(
                {
                    "name": "Dev",
                    "actors": [
                        {
                            "type": "atlassian-user-role-actor",
                            "actorUser": {"accountId": "u0"},
                        }
                    ],
                }
            )
        if p == "users/search":
            s = int(req.url.params.get("startAt", 0))
            return _ok(
                [
                    _u("3", f"u{i}", f"U{i}", f"u{i}@x.com")
                    for i in range(s, min(s + 100, 220))
                ]
            )
        if p == "label":
            return httpx.Response(404)
        return _ok({"groups": [], "isLast": True} if p == "groups/picker" else [])

    with _jira_client("cloud", large) as client:
        cap = client.inspect_capability_config()
        cap_reqs, reqs = reqs, 0
        org = client.inspect_org_structure()
    assert cap.truncated and cap.coverage["labels"] == "unavailable"
    assert cap_reqs <= MAX_INSPECT_REQUESTS and reqs <= MAX_INSPECT_REQUESTS
    assert len(cap.projects) > 0 and len(org.members) > 0 and org.truncated
    assert (
        len(json.dumps(cap.model_dump(), ensure_ascii=False).encode())
        <= MAX_INSPECT_BYTES
    )
    assert (
        len(json.dumps(org.model_dump(), ensure_ascii=False).encode())
        <= MAX_INSPECT_BYTES
    )

    sec = "sk-jira-secret-canary"
    e1, e2, e3 = SourceAuthError, RetryableSourceError, SourceUnreachable
    for arg, exc in [(401, e1), (403, e1), (429, e2), (500, e2), (None, e3)]:

        def h(req: httpx.Request, c: int | None = arg) -> httpx.Response:
            if c is None:
                raise httpx.ConnectError(f"boom {sec}", request=req)
            return httpx.Response(c, text=f"<html>{sec} Bearer x</html>")

        with _jira_client("cloud", h, secret=sec) as cl:
            fn = (
                cl.inspect_org_structure
                if arg is None
                else cl.inspect_capability_config
            )
            with pytest.raises(exc) as err:
                fn()
            msg = str(err.value)
            assert sec not in msg and "<html>" not in msg and "boom" not in msg


def test_budget_preserves_missing_email_invariant() -> None:
    users = [_u("3", f"u{i}", "王" * 190 + str(i), None) for i in range(200)]

    def handle(req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/rest/api/3/")
        if p == "users/search":
            return _ok(users[int(req.url.params.get("startAt", 0)) :][:100])
        if p == "groups/picker":
            return _ok({"groups": [{"name": f"group{i}"} for i in range(10)]})
        vals = [] if p == "project/search" else users[:50]
        return _ok({"values": vals, "isLast": True, "total": len(vals)})

    with _jira_client("cloud", handle) as cl:
        org = cl.inspect_org_structure()
    assert org.truncated and org.members
    assert {m["account_id"] for m in org.members if m["email"] is None} == {
        m["account_id"] for m in org.missing_email_members
    }
    assert org.coverage["groups"] == "partial"
    raw = json.dumps(org.model_dump(), ensure_ascii=False)
    assert len(raw.encode()) <= MAX_INSPECT_BYTES


def test_timeout_budget_and_member_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    # B3b: remaining-budget timeout + TimeoutException partial return vs search() default.
    ticks, seen_t = iter([100.0, 100.0, 124.2, 124.2, 124.2]), []
    monkeypatch.setattr(jira_client_mod.time, "monotonic", lambda: next(ticks, 130.0))

    def h_time(req: httpx.Request) -> httpx.Response:
        seen_t.append(req.extensions.get("timeout"))
        p = req.url.path.removeprefix("/rest/api/3/")
        if p == "issuetype":
            raise httpx.ReadTimeout("slow", request=req)
        d = {"values": [{"key": "P1"}]} if p == "project/search" else {"issues": []}
        return _ok(d)

    with _jira_client("cloud", h_time) as cl:
        cap = cl.inspect_capability_config()
        cl.search(datetime(2026, 1, 1, tzinfo=UTC), None)
    assert cap.truncated and cap.coverage["issue_types"] == "partial"
    assert seen_t[1]["read"] == pytest.approx(0.8, abs=0.05)  # type: ignore[index]
    assert seen_t[-1] == {"connect": 10, "read": 30, "write": 30, "pool": 30}

    # B5: rejected bot excluded in group; unconfirmed skipped; late active=False evicts.
    u1, off = _u("3", "u1", "Lin", "lin@x.com"), _u("3", "u_off", "Off", None)
    bot = _u("3", "b1", "Bot", "b@x.com", accountType="app")
    r_url = "https://jira.example.test/rest/api/3/project/P1/role/1"
    gm = [u1, off, {"accountId": "b1"}, {"accountId": "unconf"}]
    act = {"actorUser": {"accountId": "u_off", "active": False}}
    r_b5: dict[str, Any] = {
        "project/search": {"values": [{"key": "P1", "lead": {"accountId": "u_off"}}]},
        "users/search": [u1, off, bot],
        "groups/picker": {"groups": [{"name": "eng", "groupId": "g1"}]},
        "group/member": {"values": gm, "isLast": True},
        "project/P1/role": {"Dev": r_url},
        "project/P1/role/1": {"name": "Dev", "actors": [act]},
    }
    p3 = "/rest/api/3/"
    with _jira_client("cloud", lambda r: _ok(r_b5[r.url.path.removeprefix(p3)])) as cl:
        org = cl.inspect_org_structure()
    assert [m["account_id"] for m in org.members] == ["u1"]
    assert org.missing_email_members == []
    assert [m["account_id"] for m in org.groups[0]["members"]] == ["u1"]
    r0 = org.project_roles[0]
    assert r0["lead"] is None and not r0["roles"][0]["users"]
    assert org.coverage["members"] == "partial" and org.coverage["groups"] == "partial"


def test_inspect_secondary_404_403_degradation_and_malformed_fields() -> None:
    # 1. Secondary 404 must mark truncated=True and non-complete coverage; real 200 empty stays complete.
    for dep, ver in [("cloud", "3"), ("data_center", "2")]:
        u1 = _u(ver, "u1", "林澈", "lin@x.com")
        proj = {"key": "PLAT", "name": "平台", "lead": u1}

        def h_404(
            req: httpx.Request,
            v: str = ver,
            p_row: dict[str, Any] = proj,
            user: dict[str, Any] = u1,
        ) -> httpx.Response:
            p = req.url.path.removeprefix(f"/rest/api/{v}/")
            if p in ("project/PLAT/components", "groups/picker", "project/PLAT/role"):
                return httpx.Response(404)
            routes: dict[str, Any] = {
                "project/search": {"values": [p_row], "isLast": True},
                "project": [p_row],
                "issuetype": [{"name": "Task", "subtask": False}],
                "label": {"values": ["backend"], "isLast": True},
                "jql/autocompletedata/suggestions": {"results": [{"value": "backend"}]},
                "users/search": [user],
                "user/search": [user],
            }
            return _ok(routes[p])

        with _jira_client(dep, h_404) as cl:
            cap = cl.inspect_capability_config()
            org = cl.inspect_org_structure()
        assert cap.truncated is True and cap.coverage["projects"] != "complete"
        assert len(cap.projects) == 1 and cap.projects[0]["lead"] == "林澈"
        assert org.truncated is True
        assert org.coverage["groups"] == "unavailable"
        assert org.coverage["project_roles"] == "unavailable"
        assert len(org.members) == 1 and org.project_roles[0]["lead"] is not None

        proj_empty = {"key": "PLAT", "name": "平台"}

        def h_empty(
            req: httpx.Request, v: str = ver, p_row: dict[str, Any] = proj_empty
        ) -> httpx.Response:
            p = req.url.path.removeprefix(f"/rest/api/{v}/")
            routes: dict[str, Any] = {
                "project/search": {"values": [p_row], "isLast": True},
                "project": [p_row],
                "project/PLAT/components": [],
                "issuetype": [],
                "label": {"values": [], "isLast": True},
                "jql/autocompletedata/suggestions": {"results": []},
                "users/search": [],
                "user/search": [],
                "groups/picker": {"groups": []},
                "project/PLAT/role": {},
            }
            return _ok(routes[p])

        with _jira_client(dep, h_empty) as cl:
            cap_ok = cl.inspect_capability_config()
            org_ok = cl.inspect_org_structure()
        assert cap_ok.coverage["projects"] == "complete"
        assert cap_ok.coverage["issue_types"] == "complete"
        assert org_ok.coverage["groups"] == "complete"
        assert org_ok.coverage["project_roles"] == "complete"
        if ver == "3":
            assert not cap_ok.truncated and cap_ok.coverage["labels"] == "complete"
            assert not org_ok.truncated and org_ok.coverage["members"] == "complete"

    # 2. Secondary 403 degrades without losing members / leads / groups; primary 401/403 still raises.
    u1 = _u("3", "u1", "林澈", "lin@x.com")
    proj = {"key": "PLAT", "name": "平台", "lead": u1}
    r_url = "https://jira.example.test/rest/api/3/project/PLAT/role"

    def h_sec_403(req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/rest/api/3/")
        if p in (
            "group/member",
            "project/PLAT/role",
            "project/PLAT/components",
            "label",
        ):
            return httpx.Response(403, text="secret-upstream-forbidden")
        routes: dict[str, Any] = {
            "project/search": {"values": [proj], "isLast": True},
            "issuetype": [{"name": "Task", "subtask": False}],
            "users/search": [u1],
            "groups/picker": {"groups": [{"name": "eng", "groupId": "g1"}]},
        }
        return _ok(routes[p])

    with _jira_client("cloud", h_sec_403) as cl:
        cap_403 = cl.inspect_capability_config()
        org_403 = cl.inspect_org_structure()
    assert cap_403.truncated is True and cap_403.coverage["projects"] == "partial"
    assert cap_403.coverage["labels"] == "unavailable"
    assert org_403.truncated is True
    assert org_403.coverage["groups"] in ("partial", "unavailable")
    assert org_403.coverage["project_roles"] in ("partial", "unavailable")
    assert [m["account_id"] for m in org_403.members] == ["u1"]
    assert org_403.groups == [{"name": "eng", "members": [], "truncated": True}]
    assert org_403.project_roles[0]["lead"] == {
        "account_id": "u1",
        "display_name": "林澈",
    }

    # Partial role success (role/1 OK, role/2 403) marks project_roles as partial.
    def h_role_partial(req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/rest/api/3/")
        if p == "project/PLAT/role/2":
            return httpx.Response(403)
        routes: dict[str, Any] = {
            "project/search": {"values": [proj], "isLast": True},
            "users/search": [u1],
            "groups/picker": {"groups": []},
            "project/PLAT/role": {"Dev": f"{r_url}/1", "Admin": f"{r_url}/2"},
            "project/PLAT/role/1": {"name": "Dev", "actors": []},
        }
        return _ok(routes[p])

    with _jira_client("cloud", h_role_partial) as cl:
        org_part = cl.inspect_org_structure()
    assert (
        org_part.truncated is True and org_part.coverage["project_roles"] == "partial"
    )

    for primary in ("project/search", "issuetype", "users/search"):

        def h_pri_403(req: httpx.Request, target: str = primary) -> httpx.Response:
            p = req.url.path.removeprefix("/rest/api/3/")
            if p == target:
                return httpx.Response(403, text="sk-jira-secret-canary body")
            if p == "project/search":
                return _ok({"values": [proj], "isLast": True})
            return _ok([])

        with _jira_client("cloud", h_pri_403) as cl:
            fn = (
                cl.inspect_org_structure
                if primary == "users/search"
                else cl.inspect_capability_config
            )
            with pytest.raises(SourceAuthError) as err:
                fn()
            assert "sk-jira-secret-canary" not in str(err.value)

    # 3. Malformed non-dict nested fields turn into SourceUnreachable, not AttributeError.
    def h_bad_cat(req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/rest/api/3/")
        if p == "project/search":
            return _ok(
                {"values": [{"key": "PLAT", "projectCategory": "oops"}], "isLast": True}
            )
        return _ok({"values": [], "isLast": True} if p == "label" else [])

    with _jira_client("cloud", h_bad_cat) as cl:
        with pytest.raises(SourceUnreachable):
            cl.inspect_capability_config()

    def h_bad_actor(req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/rest/api/3/")
        routes: dict[str, Any] = {
            "project/search": {"values": [proj], "isLast": True},
            "users/search": [u1],
            "groups/picker": {"groups": []},
            "project/PLAT/role": {"Dev": f"{r_url}/1"},
            "project/PLAT/role/1": {"name": "Dev", "actors": [{"actorGroup": "oops"}]},
        }
        return _ok(routes[p])

    with _jira_client("cloud", h_bad_actor) as cl:
        with pytest.raises(SourceUnreachable):
            cl.inspect_org_structure()
