"""Regression tests for Phase 4 Track D2 legacy capacity/planning write freeze (D2-1..D2-4)."""

import inspect
import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.api.legacy_freeze import require_legacy_capacity_writes_unfrozen
from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.core.security import create_access_token, get_password_hash
from app.domains.access_token.models import McpSetting
from app.domains.access_token.service import create_token
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.bot import project_drafts, store
from app.domains.bot import schemas as bot_schemas
from app.domains.capability.models import (
    CapabilityDefinition,
    CapabilitySchemaVersion,
    SchemaStatus,
)
from app.domains.capacity import assistant
from app.domains.capacity.calendar import this_week
from app.domains.capacity.demand_schemas import ProjectInput
from app.domains.capacity.models import (
    CapacityAssignment,
    CapacityDemand,
    CapacityDemandEvent,
    CapacityExtensionRequest,
    CapacityProject,
    CapacityProposal,
    CapacitySetting,
    CapacityWeek,
    CapacityWorkloadRequest,
)
from app.domains.capacity.tools import CAPACITY_TOOLS
from app.domains.im import actions as im_actions
from app.domains.im.adapters.base import Event
from app.domains.im.models import ImAction
from app.domains.inbox.models import InboxItem
from app.domains.org.models import (
    Department,
    Employee,
    Organization,
    OrgMembership,
    Role,
    RoleGrant,
)
from app.domains.planning import service as planning_service
from app.domains.planning.models import PlanningCase
from app.domains.planning.tools import COORDINATION_TOOLS
from app.i18n import use_locale
from app.main import app
from app.mcp import server as mcp_server
from app.models import User
from tests.api.routes.test_mcp import call as mcp_call
from tests.api.routes.test_mcp import initialize as mcp_initialize
from tests.utils.org import delete_test_organization

ZH_FROZEN_MESSAGE = (
    "旧版部门需求协同写入已归档冻结，请前往「协作工作台」发起和确认协作安排。"
)
EN_FROZEN_MESSAGE = (
    "Legacy department demand collaboration writes are archived and frozen. "
    "Please go to the Collaboration Workbench to initiate and confirm collaboration arrangements."
)

FROZEN_ENDPOINTS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("POST", "/capacity/projects", {}),
    ("POST", "/capacity/demands", {}),
    ("POST", "/capacity/demands/{demand_id}/reply", {}),
    ("POST", "/capacity/demands/{demand_id}/change", {}),
    ("POST", "/capacity/demands/{demand_id}/respond", {}),
    ("POST", "/capacity/borrow-requests/{line_id}/decision", {}),
    ("POST", "/capacity/proposals/{proposal_id}/withdraw", {}),
    ("POST", "/capacity/demands/{demand_id}/assignments", {}),
    ("PATCH", "/capacity/assignments/{assignment_id}", {}),
    ("POST", "/capacity/assignments/{assignment_id}/extension-requests", {}),
    ("POST", "/capacity/extension-requests/{request_id}/decision", {}),
    ("POST", "/capacity/assignments/{assignment_id}/feedback", {}),
    ("POST", "/capacity/assignments/{assignment_id}/tasks", {}),
    ("DELETE", "/capacity/assignments/{assignment_id}/tasks/{task_id}", None),
    ("POST", "/planning/demands/{demand_id}/cases", None),
    ("POST", "/planning/cases/{case_id}/options", {}),
    ("POST", "/planning/cases/{case_id}/options/{option_id}/revise", {}),
)


def _seed_actor(
    db: Session,
    org_id: UUID,
    dept_id: UUID | None,
    prefix: str,
    name: str | None = None,
    *,
    role: Role | None = None,
    pwd_change: bool = False,
) -> tuple[UUID, UUID | None, dict[str, str]]:
    tag = uuid4().hex[:8]
    user = User(
        username=f"freeze-{prefix}-{tag}",
        email=f"freeze-{prefix}-{tag}@example.com",
        hashed_password=get_password_hash("Unused123!"),
        is_active=True,
        must_change_password=pwd_change,
    )
    db.add(user)
    db.flush()
    emp = (
        Employee(org_id=org_id, department_id=dept_id, display_name=name)
        if dept_id and name
        else None
    )
    if emp is not None:
        db.add(emp)
        db.flush()
    mem = OrgMembership(
        org_id=org_id, user_id=user.id, employee_id=emp.id if emp else None
    )
    db.add(mem)
    db.flush()
    if role is not None:
        db.add(
            RoleGrant(
                org_id=org_id,
                membership_id=mem.id,
                role=role,
                department_id=dept_id if role == Role.DEPT_MANAGER else None,
            )
        )
    hdrs = {
        "Authorization": f"Bearer {create_access_token(user.id, expires_delta=timedelta(minutes=15))}"
    }
    return user.id, (emp.id if emp else None), hdrs


@pytest.fixture(scope="module")
def freeze_env() -> Generator[dict[str, Any]]:
    with Session(engine) as db:
        org = Organization(
            slug=f"freeze-{uuid4().hex[:8]}", name="Legacy Freeze Test Org"
        )
        foreign_org = Organization(
            slug=f"freeze-foreign-{uuid4().hex[:8]}", name="Foreign Org"
        )
        db.add_all([org, foreign_org])
        db.flush()
        dept_a, dept_b = (
            Department(org_id=org.id, name="Dept A"),
            Department(org_id=org.id, name="Dept B"),
        )
        foreign_dept = Department(org_id=foreign_org.id, name="Foreign Dept")
        db.add_all([dept_a, dept_b, foreign_dept])
        db.flush()
        admin_uid, emp_a_id, admin_headers = _seed_actor(
            db, org.id, dept_a.id, "admin", "User A", role=Role.ORG_ADMIN
        )
        mgr_b_uid, emp_b_id, mgr_b_headers = _seed_actor(
            db, org.id, dept_b.id, "mgrb", "User B", role=Role.DEPT_MANAGER
        )
        emp_b2_uid, emp_b2_id, emp_b2_headers = _seed_actor(
            db, org.id, dept_b.id, "empb2", "User B2"
        )
        pwd_uid, _, pwd_change_headers = _seed_actor(
            db, org.id, None, "pwd", pwd_change=True
        )
        foreign_uid, _, foreign_headers = _seed_actor(
            db, foreign_org.id, foreign_dept.id, "foreign", "Foreign User"
        )
        assert emp_a_id is not None and emp_b_id is not None and emp_b2_id is not None
        db.add(
            CapacitySetting(org_id=org.id, enabled=True, updated_by_user_id=admin_uid)
        )

        schema_ver = CapabilitySchemaVersion(
            org_id=org.id, version=1, status=SchemaStatus.ACTIVE
        )
        db.add(schema_ver)
        db.flush()
        rubric = {
            "levels": [
                {
                    "key": "routine",
                    "label": "Routine",
                    "description": "Routine delivery",
                }
            ]
        }
        db.add(
            CapabilityDefinition(
                org_id=org.id,
                schema_version_id=schema_ver.id,
                key="backend",
                name="Backend",
                level_rubric=rubric,
            )
        )

        week = this_week(db, org.id)
        project = CapacityProject(
            org_id=org.id,
            title="Archived Legacy Project",
            description="Read-only historical project",
            requesting_department_id=dept_a.id,
            requester_user_id=admin_uid,
        )
        db.add(project)
        db.flush()
        demand = CapacityDemand(
            org_id=org.id,
            project_id=project.id,
            role_name="Backend",
            requesting_department_id=dept_a.id,
            requester_user_id=admin_uid,
            target_department_id=dept_b.id,
            capability_key="backend",
            capability_name="Backend",
            window_start=week,
            window_end=week + timedelta(days=4),
            description="Archived historical demand",
        )
        db.add(demand)
        db.flush()
        assignment = CapacityAssignment(
            org_id=org.id,
            demand_id=demand.id,
            employee_id=emp_b_id,
            start_date=week,
            due_date=week + timedelta(days=4),
            allocation_percent=40,
            assigned_by_user_id=mgr_b_uid,
        )
        db.add(assignment)
        db.flush()
        mgr_b_principal = Principal(
            ActorKind.USER, org.id, mgr_b_uid, emp_b_id, False, frozenset({dept_b.id})
        )
        planning_case = planning_service.create_case(mgr_b_principal, db, demand.id)
        db.commit()

        user_ids = [admin_uid, mgr_b_uid, emp_b2_uid, pwd_uid, foreign_uid]
        org_id, foreign_org_id = org.id, foreign_org.id
        env: dict[str, Any] = {
            "org_id": org_id,
            "base_url": f"/api/v1/orgs/{org_id}",
            "admin_uid": admin_uid,
            "mgr_b_uid": mgr_b_uid,
            "emp_b2_uid": emp_b2_uid,
            "dept_a_id": dept_a.id,
            "dept_b_id": dept_b.id,
            "emp_a_id": emp_a_id,
            "emp_b_id": emp_b_id,
            "emp_b2_id": emp_b2_id,
            "week": week,
            "project_id": project.id,
            "demand_id": demand.id,
            "assignment_id": assignment.id,
            "case_id": planning_case.id,
            "admin_headers": admin_headers,
            "mgr_b_headers": mgr_b_headers,
            "emp_b2_headers": emp_b2_headers,
            "pwd_change_headers": pwd_change_headers,
            "foreign_headers": foreign_headers,
        }
    try:
        yield env
    finally:
        with Session(engine) as cleanup:
            delete_test_organization(cleanup, org_id, foreign_org_id)
            for uid in user_ids:
                user = cleanup.get(User, uid)
                if user is not None:
                    cleanup.delete(user)
            cleanup.commit()


def _format_path(base_url: str, template: str, env: dict[str, Any]) -> str:
    return base_url + template.format(
        demand_id=env["demand_id"],
        line_id=uuid4(),
        proposal_id=uuid4(),
        assignment_id=env["assignment_id"],
        request_id=uuid4(),
        task_id=uuid4(),
        case_id=env["case_id"],
        option_id=uuid4(),
    )


DML_OPS = {"INSERT", "UPDATE", "DELETE", "REPLACE", "MERGE", "TRUNCATE"}


@contextmanager
def _track_dml() -> Generator[list[str]]:
    dml: list[str] = []

    def _on_sql(_c: Any, _cur: Any, stmt: str, *_a: Any) -> None:
        if stmt.lstrip().split(None, 1)[0].upper() in DML_OPS:
            dml.append(stmt)

    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        yield dml
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)


@pytest.mark.parametrize(
    ("locale", "expected_message"),
    [("zh-CN", ZH_FROZEN_MESSAGE), ("en", EN_FROZEN_MESSAGE)],
)
@pytest.mark.parametrize(("method", "template", "payload"), FROZEN_ENDPOINTS)
def test_all_17_legacy_write_endpoints_return_410_without_override(
    client: TestClient,
    freeze_env: dict[str, Any],
    method: str,
    template: str,
    payload: dict[str, Any] | None,
    locale: str,
    expected_message: str,
) -> None:
    """D2-1: All 17 legacy write endpoints return 410 in zh-CN/en with zero SQL DML executed."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    path = _format_path(freeze_env["base_url"], template, freeze_env)
    with _track_dml() as dml:
        res = client.request(
            method,
            path,
            headers={**freeze_env["admin_headers"], "Accept-Language": locale},
            json=payload,
        )
    assert res.status_code == 410, f"{method} {path}: {res.text}"
    assert res.json()["detail"] == {
        "code": "legacy_capacity_write_frozen",
        "message": expected_message,
        "migrate_to": "/collab",
    }
    assert dml == []


def test_frozen_real_record_patch_and_valid_create_preserve_state(
    client: TestClient, db: Session, freeze_env: dict[str, Any]
) -> None:
    """D2-1: Realistic write payloads against real records return 410 without in-place mutation."""
    e = freeze_env
    base, aid, did, wk = e["base_url"], e["assignment_id"], e["demand_id"], e["week"]
    before_a, before_d = db.get(CapacityAssignment, aid), db.get(CapacityDemand, did)
    assert before_a is not None and before_d is not None
    snap_a, snap_d = before_a.model_dump(mode="json"), before_d.model_dump(mode="json")
    demand_body = {
        "project_id": str(e["project_id"]),
        "role_name": "Backend",
        "target_department_id": str(e["dept_b_id"]),
        "capability_key": "backend",
        "window_start": wk.isoformat(),
        "window_end": (wk + timedelta(days=4)).isoformat(),
        "description": "Should stay frozen",
    }
    with _track_dml() as dml:
        p_res = client.patch(
            f"{base}/capacity/assignments/{aid}",
            headers=e["mgr_b_headers"],
            json={"status": "done"},
        )
        d_res = client.post(
            f"{base}/capacity/demands", headers=e["admin_headers"], json=demand_body
        )
    assert p_res.status_code == 410 and d_res.status_code == 410 and dml == []
    db.expire_all()
    after_a, after_d = db.get(CapacityAssignment, aid), db.get(CapacityDemand, did)
    assert after_a is not None and after_a.model_dump(mode="json") == snap_a
    assert after_d is not None and after_d.model_dump(mode="json") == snap_d


@pytest.mark.parametrize(
    ("method", "template", "payload"),
    [
        ("POST", "/capacity/demands", {}),
        ("POST", "/capacity/demands/{demand_id}/assignments", {}),
        ("POST", "/capacity/assignments/{assignment_id}/feedback", {}),
        ("POST", "/planning/demands/{demand_id}/cases", None),
    ],
)
def test_frozen_endpoints_still_enforce_auth_and_tenant_before_410(
    client: TestClient,
    freeze_env: dict[str, Any],
    method: str,
    template: str,
    payload: dict[str, Any] | None,
) -> None:
    """D2-4: Unauthenticated, password-change-required, and cross-tenant calls fail authz before 410."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    path = _format_path(freeze_env["base_url"], template, freeze_env)
    for hdrs, code in (
        (None, 401),
        (freeze_env["pwd_change_headers"], 403),
        (freeze_env["foreign_headers"], 404),
    ):
        assert (
            client.request(method, path, headers=hdrs, json=payload).status_code == code
        )


def test_legacy_readonly_gets_and_feasibility_remain_available(
    client: TestClient, freeze_env: dict[str, Any]
) -> None:
    """D2-2: Historical GET endpoints and read-only POST /planning/feasibility stay 200 OK."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    e = freeze_env
    base, ah, mh = e["base_url"], e["admin_headers"], e["mgr_b_headers"]
    pid, did, aid, cid, db_id, wk = (
        e["project_id"],
        e["demand_id"],
        e["assignment_id"],
        e["case_id"],
        e["dept_b_id"],
        e["week"],
    )
    get_cases = (
        ("/capacity/departments", ah),
        (
            f"/capacity/reference?target_department_id={db_id}&capability_key=backend",
            ah,
        ),
        ("/capacity/projects", ah),
        (f"/capacity/projects/{pid}", ah),
        ("/capacity/demands", ah),
        (f"/capacity/demands/{did}", ah),
        (f"/capacity/demands/{did}/history", ah),
        (f"/capacity/demands/{did}/basis", mh),
        ("/capacity/borrow-requests", ah),
        (f"/capacity/demands/{did}/assignments", mh),
        ("/capacity/assignments/me", mh),
        ("/capacity/extension-requests", mh),
        ("/capacity/assignments/active-borrows", mh),
        ("/capacity/assignments/feedback", mh),
        (f"/capacity/assignments/{aid}/tracking", mh),
        (f"/capacity/assignments/{aid}/tasks/search?q=task", mh),
        (f"/capacity/demands/{did}/tracking", ah),
        (f"/planning/cases/{cid}", mh),
    )
    bodies: dict[str, Any] = {}
    for s, h in get_cases:
        res = client.get(f"{base}{s}", headers=h)
        assert res.status_code == 200, f"GET {s} failed: {res.text}"
        bodies[s] = res.json()
    assert str(pid) in {x["id"] for x in bodies["/capacity/projects"]}
    assert bodies[f"/capacity/projects/{pid}"]["title"] == "Archived Legacy Project"
    assert str(did) in {x["id"] for x in bodies["/capacity/demands"]["data"]}
    assert (
        bodies[f"/capacity/demands/{did}"]["description"]
        == "Archived historical demand"
    )
    assert str(aid) in {
        x["id"] for x in bodies[f"/capacity/demands/{did}/assignments"]["data"]
    }
    assert str(aid) in {x["id"] for x in bodies["/capacity/assignments/me"]["data"]}
    feas_body = {
        "capability_key": "backend",
        "window_start": wk.isoformat(),
        "window_end": (wk + timedelta(days=4)).isoformat(),
    }
    assert (
        client.post(
            f"{base}/planning/feasibility", headers=ah, json=feas_body
        ).status_code
        == 200
    )


def test_preserved_workload_forecast_and_collab_writes_unfrozen(
    client: TestClient, freeze_env: dict[str, Any]
) -> None:
    """D2-3: Preserved 8+2 personal capacity/forecast writes and /collab/* writes stay functional."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    e = freeze_env
    base, ah, mh, eh, wk = (
        e["base_url"],
        e["admin_headers"],
        e["mgr_b_headers"],
        e["emp_b2_headers"],
        e["week"],
    )
    ws, d1, d4 = (
        wk.isoformat(),
        (wk + timedelta(days=1)).isoformat(),
        (wk + timedelta(days=4)).isoformat(),
    )
    preserved = (
        ("PUT", "/capacity-settings", ah, {"enabled": True}, 200),
        (
            "POST",
            "/capacity/unavailability",
            mh,
            {"employee_id": str(e["emp_b_id"]), "start_date": ws, "end_date": d1},
            200,
        ),
        ("PUT", "/capacity/forecast-policies", ah, {"retention_rate": 0.5}, 200),
        (
            "POST",
            "/collab/goals",
            ah,
            {
                "title": "New Microkernel Goal",
                "target_start": ws,
                "target_end": d4,
                "context_department_id": str(e["dept_a_id"]),
            },
            201,
        ),
    )
    for m, s, h, b, c in preserved:
        assert client.request(m, f"{base}{s}", headers=h, json=b).status_code == c
    wk_res = client.put(
        f"{base}/capacity/weeks",
        headers=mh,
        json={
            "items": [{"employee_id": str(e["emp_b2_id"]), "other_percent": 45}],
            "start_week": ws,
            "end_week": ws,
        },
    )
    assert (
        wk_res.status_code == 200
        and wk_res.json()["data"][0]["confirmed_percent"] == 45
    )
    req_body = {
        "start_week": ws,
        "end_week": ws,
        "requested_percent": 60,
        "reason": "Sprint peak",
    }
    req_res = client.post(
        f"{base}/capacity/workloads/me/requests", headers=eh, json=req_body
    )
    assert req_res.status_code == 200
    req_id = req_res.json()["id"]
    my_wl = client.get(f"{base}/capacity/workloads/me", headers=eh)
    assert my_wl.status_code == 200 and my_wl.json()["confirmed_percent"] == 45
    assert req_id in {r["id"] for r in my_wl.json()["requests"]}
    dec = client.post(
        f"{base}/capacity/workload-requests/{req_id}/decision",
        headers=mh,
        json={"approve": True},
    )
    assert dec.status_code == 200 and dec.json()["status"] == "approved"


def _principals(e: dict[str, Any]) -> tuple[Principal, Principal, Principal]:
    oid = e["org_id"]
    return (
        Principal(
            ActorKind.USER, oid, e["admin_uid"], e["emp_a_id"], True, frozenset()
        ),
        Principal(
            ActorKind.USER,
            oid,
            e["mgr_b_uid"],
            e["emp_b_id"],
            False,
            frozenset({e["dept_b_id"]}),
        ),
        Principal(
            ActorKind.USER, oid, e["emp_b2_uid"], e["emp_b2_id"], False, frozenset()
        ),
    )


def _save_card(db: Session, sess: Any, p: Principal, card: bot_schemas.Message) -> None:
    store.append_message(
        db,
        sess,
        "assistant",
        {
            **bot_schemas.TurnResponse(messages=[card]).model_dump(mode="json"),
            "scope": store.session_scope(db, p),
        },
    )


def test_cb1_zero_production_env_backdoor(monkeypatch: pytest.MonkeyPatch) -> None:
    """CB1: Default production freeze has no env override and EXTERNAL_MCP_ENABLED stays False."""
    assert assistant._PHASE5A_LEGACY_CARD_TEST_COMPAT is False
    assert project_drafts._PHASE5A_LEGACY_PROJECT_DRAFT_TEST_COMPAT is False
    assert mcp_server._PHASE5A_LEGACY_MCP_TOOLS_TEST_COMPAT is False
    assert settings.EXTERNAL_MCP_ENABLED is False
    for mod in (assistant, project_drafts, mcp_server):
        src = inspect.getsource(mod)
        assert "os.environ" not in src and "os.getenv" not in src
    for key in (
        "PHASE5A_LEGACY_CARD_TEST_COMPAT",
        "PHASE5A_LEGACY_PROJECT_DRAFT_TEST_COMPAT",
        "PHASE5A_LEGACY_MCP_TOOLS_TEST_COMPAT",
    ):
        monkeypatch.setenv(key, "1")
    assert assistant._PHASE5A_LEGACY_CARD_TEST_COMPAT is False
    assert project_drafts._PHASE5A_LEGACY_PROJECT_DRAFT_TEST_COMPAT is False
    assert mcp_server._PHASE5A_LEGACY_MCP_TOOLS_TEST_COMPAT is False


def test_cb1_legacy_capacity_cards_frozen_web_and_im_while_retained_work(
    client: TestClient, db: Session, freeze_env: dict[str, Any]
) -> None:
    """CB1-1 & CB1-2: Legacy cards are blocked on Web/IM with /collab link while cancel and personal cards work."""
    e = freeze_env
    org_id, wk = e["org_id"], e["week"]
    _, mgr_p, emp_p = _principals(e)
    d0, d4, d7, d8, d11 = (
        (wk + timedelta(days=n)).isoformat() for n in (0, 4, 7, 8, 11)
    )

    def legacy_card(kind: str) -> bot_schemas.CapacityCard:
        cid = uuid4()
        args = {
            "demand": {
                "requesting_department_id": str(e["dept_a_id"]),
                "target_department_id": str(e["dept_b_id"]),
                "capability_key": "backend",
                "headcount": 1,
                "allocation_percent": 50,
                "window_start": d0,
                "window_end": d4,
                "description": "Legacy frozen card",
            },
            "demand_response": {
                "demand_id": str(e["demand_id"]),
                "action": "withdraw",
                "revision": 1,
            },
            "demand_reply": {
                "demand_id": str(e["demand_id"]),
                "revision": 1,
                "outcome": "can_do",
                "start_date": d0,
                "end_date": d4,
                "text": "Legacy reply",
            },
            "extension_request": {
                "assignment_id": str(e["assignment_id"]),
                "requested_due_date": d11,
                "reason": "Legacy extension",
            },
        }[kind]
        return bot_schemas.CapacityCard(
            card_id=cid,
            kind=kind,  # type: ignore[arg-type]
            title=f"Legacy {kind}",
            content="Pending legacy card",
            arguments=args,
            actions=[
                bot_schemas.CapacityAction(action="confirm_capacity", card_id=cid),
                bot_schemas.CapacityAction(action="cancel_capacity", card_id=cid),
            ],
        )

    def legacy_counts() -> list[int]:
        return [
            len(db.exec(select(m).where(m.org_id == org_id)).all())
            for m in (
                CapacityDemand,
                CapacityDemandEvent,
                CapacityProposal,
                CapacityAssignment,
                CapacityExtensionRequest,
                InboxItem,
            )
        ]

    before_counts = legacy_counts()
    web_sess = store.create_session(db, mgr_p, channel="web")
    db.commit()

    for locale, expected_msg, expected_link in (
        ("zh-CN", ZH_FROZEN_MESSAGE, "前往协作工作台"),
        ("en", EN_FROZEN_MESSAGE, "Go to Collaboration Workbench"),
    ):
        with use_locale(locale):
            for kind in (
                "demand",
                "demand_response",
                "demand_reply",
                "extension_request",
            ):
                card = legacy_card(kind)
                with _track_dml() as dml:
                    failed = assistant.act(db, mgr_p, web_sess, [card], card.actions[0])
                    cancelled = assistant.act(
                        db, mgr_p, web_sess, [card], card.actions[1]
                    )
                assert dml == []
                assert failed.status == "failed" and failed.actions == []
                assert failed.result == expected_msg
                assert failed.detail_link == bot_schemas.CardLink(
                    label=expected_link, href="/collab"
                )
                assert cancelled.status == "cancelled" and cancelled.actions == []

    old, new = legacy_card("demand_reply"), legacy_card("demand_reply")
    with use_locale("en"), _track_dml() as dml:
        old_failed = assistant.act(db, mgr_p, web_sess, [old, new], old.actions[0])
        old_cancelled = assistant.act(db, mgr_p, web_sess, [old, new], old.actions[1])
    assert old_failed.status == "failed" and old_failed.result == EN_FROZEN_MESSAGE
    assert old_failed.detail_link == bot_schemas.CardLink(
        label="Go to Collaboration Workbench", href="/collab"
    )
    assert old_cancelled.status == "cancelled" and dml == []

    persisted_web = legacy_card("demand_reply")
    _save_card(db, web_sess, mgr_p, persisted_web)
    db.commit()
    web_res = client.post(
        f"/api/v1/bot/sessions/{web_sess.id}/actions",
        params={"org_id": str(org_id)},
        headers={**e["mgr_b_headers"], "Accept-Language": "en"},
        json=persisted_web.actions[0].model_dump(mode="json"),
    )
    assert web_res.status_code == 200, web_res.text
    web_card = bot_schemas.CapacityCard.model_validate(web_res.json()["messages"][0])
    assert web_card.status == "failed" and web_card.result == EN_FROZEN_MESSAGE
    assert web_card.detail_link == bot_schemas.CardLink(
        label="Go to Collaboration Workbench", href="/collab"
    )

    for platform in ("feishu", "slack"):
        im_sess = store.create_session(
            db,
            mgr_p,
            channel=platform,
            external_chat_id=f"chat-{platform}",
            bot_identity="bot-1",
        )
        im_card = legacy_card("extension_request")
        _save_card(db, im_sess, mgr_p, im_card)
        tok = f"tok-{platform}-{uuid4().hex[:8]}"
        im_row = ImAction(
            token=tok,
            org_id=org_id,
            platform=platform,
            bot_identity="bot-1",
            employee_id=e["emp_b_id"],
            session_id=im_sess.id,
            external_chat_id=f"chat-{platform}",
            message_id=f"msg-{platform}",
            action=im_card.actions[0].model_dump(mode="json"),
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
        db.add(im_row)
        db.commit()
        ev = Event(
            org_id,
            platform,
            f"ev-{uuid4().hex[:6]}",
            "u1",
            f"chat-{platform}",
            True,
            callback_id="cb",
            token=tok,
            message_id=f"msg-{platform}",
        )
        reply = im_actions.callback(db, mgr_p, ev, "bot-1")
        assert isinstance(reply, im_actions.Reply)
        im_res_card = reply.response.messages[0]
        assert isinstance(im_res_card, bot_schemas.CapacityCard)
        assert (
            im_res_card.status == "failed" and im_res_card.result == ZH_FROZEN_MESSAGE
        )
        assert im_res_card.detail_link == bot_schemas.CardLink(
            label="前往协作工作台", href="/collab"
        )
        db.refresh(im_row)
        assert im_row.consumed_at is not None

    assert legacy_counts() == before_counts

    emp_sess = store.create_session(db, emp_p, channel="web")
    retained = (
        (emp_p, emp_sess, "leave", {"start_date": d7, "end_date": d8}),
        (
            emp_p,
            emp_sess,
            "workload_request",
            {
                "start_week": d7,
                "end_week": d7,
                "requested_percent": 35,
                "reason": "Retained card check",
            },
        ),
        (
            mgr_p,
            web_sess,
            "team_workload",
            {
                "employee_id": str(e["emp_b2_id"]),
                "other_percent": 50,
                "start_week": d7,
                "end_week": d7,
            },
        ),
    )
    db.commit()
    for actor_p, sess, kind, args in retained:
        cid = uuid4()
        card = bot_schemas.CapacityCard(
            card_id=cid,
            kind=kind,  # type: ignore[arg-type]
            title=kind,
            content=kind,
            arguments=args,
            actions=[
                bot_schemas.CapacityAction(action="confirm_capacity", card_id=cid)
            ],
        )
        assert (
            assistant.act(db, actor_p, sess, [card], card.actions[0]).status
            == "confirmed"
        )
    db.commit()
    assert db.exec(
        select(CapacityWorkloadRequest).where(
            CapacityWorkloadRequest.org_id == org_id,
            CapacityWorkloadRequest.reason == "Retained card check",
        )
    ).all()
    assert db.exec(
        select(CapacityWeek).where(
            CapacityWeek.org_id == org_id,
            CapacityWeek.employee_id == e["emp_b2_id"],
            CapacityWeek.other_percent == 50,
        )
    ).all()


def test_cb1_project_draft_confirm_frozen_410_and_readonly_kept(
    client: TestClient, db: Session, freeze_env: dict[str, Any]
) -> None:
    """CB1-3: Feishu & Web project draft confirmation returns 410 Gone with zero DML while GET stays 200."""
    e = freeze_env
    org_id, wk = e["org_id"], e["week"]
    admin_p, _, _ = _principals(e)
    body = ProjectInput.model_validate(
        {
            "title": "Frozen Feishu Draft",
            "description": "Should stay frozen",
            "requesting_department_id": str(e["dept_a_id"]),
            "roles": [
                {
                    "role_name": "Backend",
                    "target_department_id": str(e["dept_b_id"]),
                    "capability_key": "backend",
                    "window_start": wk.isoformat(),
                    "window_end": (wk + timedelta(days=4)).isoformat(),
                    "description": "Role work",
                }
            ],
        }
    )
    feishu_sess = store.create_session(db, admin_p, channel="feishu")
    feishu_cards: list[bot_schemas.Message] = []
    project_drafts.prepare(db, admin_p, feishu_sess, feishu_cards, body)
    feishu_card = feishu_cards[-1]
    assert (
        isinstance(feishu_card, bot_schemas.ProjectDraftCard) and feishu_card.web_link
    )
    token = parse_qs(urlsplit(feishu_card.web_link).query)["draft"][0]
    store.append_message(
        db,
        feishu_sess,
        "assistant",
        bot_schemas.TurnResponse(messages=feishu_cards).model_dump(mode="json"),
    )

    web_sess = store.create_session(db, admin_p, channel="web")
    web_cards: list[bot_schemas.Message] = []
    project_drafts.prepare(db, admin_p, web_sess, web_cards, body)
    web_card = web_cards[-1]
    assert isinstance(web_card, bot_schemas.ProjectDraftCard)
    store.append_message(
        db,
        web_sess,
        "assistant",
        bot_schemas.TurnResponse(messages=web_cards).model_dump(mode="json"),
    )
    db.commit()

    before_projects = len(
        db.exec(select(CapacityProject).where(CapacityProject.org_id == org_id)).all()
    )
    get_res = client.get(
        "/api/v1/bot/sessions/project-drafts/feishu",
        headers=e["admin_headers"],
        params={"org_id": str(org_id), "draft": token},
    )
    assert (
        get_res.status_code == 200 and get_res.json()["project"]["title"] == body.title
    )

    for hdrs, code in (
        (None, 401),
        (e["pwd_change_headers"], 403),
        (e["foreign_headers"], 404),
        (e["mgr_b_headers"], 404),
    ):
        assert (
            client.post(
                "/api/v1/bot/sessions/project-drafts/feishu",
                headers=hdrs,
                params={"org_id": str(org_id), "draft": token},
            ).status_code
            == code
        )

    targets = (
        (
            feishu_sess,
            "/api/v1/bot/sessions/project-drafts/feishu",
            {"params": {"org_id": str(org_id), "draft": token}},
        ),
        (
            web_sess,
            f"/api/v1/bot/sessions/{web_sess.id}/actions",
            {
                "params": {"org_id": str(org_id)},
                "json": web_card.actions[0].model_dump(mode="json"),
            },
        ),
    )
    for busy in (False, True):
        if busy:
            for sess, _, _ in targets:
                sess.lease_until = datetime.now(UTC) + timedelta(minutes=5)
                db.add(sess)
            db.commit()
        for locale, expected_msg in (
            ("zh-CN", ZH_FROZEN_MESSAGE),
            ("en", EN_FROZEN_MESSAGE),
        ):
            for _, url_path, post_kwargs in targets:
                with _track_dml() as dml:
                    res = client.post(
                        url_path,
                        headers={**e["admin_headers"], "Accept-Language": locale},
                        **post_kwargs,
                    )
                assert res.status_code == 410 and dml == []
                assert res.json()["detail"] == {
                    "code": "legacy_capacity_write_frozen",
                    "message": expected_msg,
                    "migrate_to": "/collab",
                }
        if not busy:
            for locale in ("zh-CN", "en"):
                with use_locale(locale), pytest.raises(Exception) as exc_info:
                    project_drafts.confirm(
                        db, admin_p, feishu_sess, feishu_cards, feishu_card.actions[0]
                    )
                assert getattr(exc_info.value, "status_code", None) == 410
        else:
            for sess, _, _ in targets:
                sess.lease_until = None
                db.add(sess)
            db.commit()

    assert (
        len(
            db.exec(
                select(CapacityProject).where(CapacityProject.org_id == org_id)
            ).all()
        )
        == before_projects
    )


@pytest.mark.usefixtures("enable_external_mcp")
def test_cb1_external_mcp_freezes_legacy_writes_and_keeps_workload_and_reads(
    client: TestClient,
    db: Session,
    freeze_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CB1-4: MCP hides and rejects frozen write tools while keeping reads and request_workload_change."""
    e = freeze_env
    org_id, wk = e["org_id"], e["week"]
    admin_p, mgr_p, _ = _principals(e)
    d0, d4, d11 = ((wk + timedelta(days=n)).isoformat() for n in (0, 4, 11))
    if db.get(McpSetting, org_id) is None:
        db.add(McpSetting(org_id=org_id, updated_by=e["admin_uid"], enabled=True))
        db.flush()
    tokens = {
        role: create_token(db, actor, f"CB1-{role}").token
        for role, actor in (("admin", admin_p), ("mgr", mgr_p))
    }
    db.commit()
    hdrs = {
        role: mcp_initialize(
            client,
            {
                "Authorization": f"Bearer {tok}",
                "Accept": "application/json, text/event-stream",
            },
            name=f"CB1-{role}",
        )
        for role, tok in tokens.items()
    }

    listed_res = client.post(
        "/mcp",
        headers=hdrs["mgr"],
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert listed_res.status_code == 200, listed_res.text
    listed_names = {t["name"] for t in listed_res.json()["result"]["tools"]}
    frozen_names = {
        "submit_demand",
        "reply_demand",
        "respond_demand",
        "request_extension",
        "simulate_plan",
    }
    assert not (frozen_names & listed_names)
    assert not (frozen_names & set(mcp_server.available_tools(mgr_p, db)))
    assert not (frozen_names & set(mcp_server.available_tools(admin_p, db)))
    assert {
        "request_workload_change",
        "get_my_workload",
        "list_demands",
        "get_demand",
        "list_projects",
        "get_project",
        "read_coordination_context",
        "inspect_capacity",
        "search_qualified_candidates",
        "compare_plan_options",
        "get_approval_status",
    } <= listed_names

    # Use an authorized caller for every frozen tool so rejection can only come from the freeze gate.
    frozen_calls = (
        (
            "admin",
            "submit_demand",
            {
                "requesting_department_id": str(e["dept_a_id"]),
                "target_department_id": str(e["dept_b_id"]),
                "capability_key": "backend",
                "headcount": 1,
                "allocation_percent": 50,
                "window_start": wk.isoformat(),
                "window_end": (wk + timedelta(days=4)).isoformat(),
                "description": "Blocked MCP demand",
            },
        ),
        (
            "mgr",
            "reply_demand",
            {
                "demand_id": str(e["demand_id"]),
                "revision": 1,
                "outcome": "can_do",
                "start_date": wk.isoformat(),
                "end_date": (wk + timedelta(days=4)).isoformat(),
                "text": "Blocked MCP reply",
            },
        ),
        (
            "admin",
            "respond_demand",
            {"demand_id": str(e["demand_id"]), "action": "withdraw", "revision": 1},
        ),
        (
            "mgr",
            "request_extension",
            {
                "assignment_id": str(e["assignment_id"]),
                "requested_due_date": (wk + timedelta(days=11)).isoformat(),
                "reason": "Blocked MCP extension",
            },
        ),
        ("mgr", "simulate_plan", {"demand_id": str(e["demand_id"])}),
    )

    def count_rows(model: Any) -> int:
        return len(db.exec(select(model).where(model.org_id == org_id)).all())

    before = (
        count_rows(CapacityDemand),
        count_rows(CapacityExtensionRequest),
        count_rows(PlanningCase),
    )
    cap_audits = select(AuditEvent).where(
        AuditEvent.org_id == org_id, AuditEvent.action.like("capacity.%")
    )
    before_cap_audits = len(db.exec(cap_audits).all())

    dispatched: list[str] = []
    for bypass in (False, True):
        with monkeypatch.context() as mp:
            if bypass:
                spied = {
                    t.name: replace(
                        t,
                        handler=lambda *_a, _n=t.name, **_kw: dispatched.append(_n),
                    )
                    for t in (*CAPACITY_TOOLS, *COORDINATION_TOOLS)
                }
                mp.setattr(mcp_server, "available_tools", lambda _p, _s, _m=spied: _m)
            for role, tool_name, args in frozen_calls:
                mcp_audits = select(AuditEvent).where(
                    AuditEvent.org_id == org_id,
                    AuditEvent.action == "mcp.tool_called",
                )
                seen_ids = {row.id for row in db.exec(mcp_audits).all()}
                db.rollback()
                res = mcp_call(client, hdrs[role], tool_name, args)
                assert res["isError"] is True
                text = res["content"][0]["text"]
                if tool_name == "simulate_plan":
                    assert text == "操作未完成，请检查权限或参数"
                else:
                    assert json.loads(text) == {"status": 404, "detail": "工具不存在"}
                added = [
                    row for row in db.exec(mcp_audits).all() if row.id not in seen_ids
                ]
                assert len(added) == 1 and added[0].target_id is None
        assert dispatched == []

    assert (
        count_rows(CapacityDemand),
        count_rows(CapacityExtensionRequest),
        count_rows(PlanningCase),
    ) == before
    assert len(db.exec(cap_audits).all()) == before_cap_audits

    wl_res = mcp_call(
        client,
        hdrs["mgr"],
        "request_workload_change",
        {
            "start_week": (wk + timedelta(days=14)).isoformat(),
            "end_week": (wk + timedelta(days=14)).isoformat(),
            "requested_percent": 55,
            "reason": "MCP retained personal workload",
        },
    )
    assert not wl_res.get("isError")
    assert db.exec(
        select(CapacityWorkloadRequest).where(
            CapacityWorkloadRequest.org_id == org_id,
            CapacityWorkloadRequest.reason == "MCP retained personal workload",
        )
    ).all()
