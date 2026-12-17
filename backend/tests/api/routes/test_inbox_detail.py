from collections.abc import Generator
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, inspect, text
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.core.security import create_access_token, get_password_hash
from app.domains.base import utc_now
from app.domains.capability.schemas import DictionaryDefinition
from app.domains.capability.service import save_version
from app.domains.capacity.calendar import this_week
from app.domains.capacity.models import (
    CapacityRequestStatus,
    CapacitySetting,
    CapacityWeek,
    CapacityWeekForecast,
    CapacityWorkloadRequest,
)
from app.domains.change_request import employee
from app.domains.change_request.models import ItemDecision
from app.domains.change_request.schemas import ItemInput
from app.domains.evidence.models import EvidenceKind, Visibility
from app.domains.evidence.service import append_evidence
from app.domains.inbox.models import InboxItem, InboxKind, InboxTargetType
from app.domains.inbox.service import (
    ARCHIVED_EXTENSION_NOTICE_MESSAGE,
    REDACTED_EXTENSION_RECEIPT_MESSAGE,
    _resolve_target,
    add_item,
)
from app.domains.org.models import (
    Department,
    Employee,
    Organization,
    OrgMembership,
    ReportingLine,
    Role,
    RoleGrant,
)
from app.domains.review import service as review_service
from app.domains.review.schemas import DecisionInput
from app.i18n import EN_CATALOG
from app.models import User
from tests.api.routes.test_reviews import actor, manager
from tests.utils.migrations import migrate
from tests.utils.org import delete_test_organization


def test_inbox_capacity_links_migration_roundtrip(migration_engine: Engine) -> None:
    previous = "d1215001bc01"
    target = "c910001bc001"
    for action, revision in [
        ("downgrade", previous),
        ("upgrade", target),
        ("downgrade", previous),
        ("upgrade", target),
    ]:
        migrate(migration_engine, action, revision)
        assert inspect(migration_engine).has_table("capacity_inbox_link") == (
            action == "upgrade"
        )


def test_profile_approval_inbox_detail_and_no_restricted_leak(
    demo: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = demo
    subject = employees["E02"]
    emp = actor(db, subject.org_id, "employee.platform@demo.example.com")
    mgr = manager(db, demo)

    secret_evidence_text = "绝密受限证据原文_SENTINEL_1213"
    evidence, _ = append_evidence(
        db,
        org_id=subject.org_id,
        subject_employee_id=subject.id,
        kind=EvidenceKind.SELF_REPORT,
        source="self_report:web",
        source_ref="inbox-detail-test",
        title="员工受限自述",
        content={"text": secret_evidence_text},
        visibility=Visibility.RESTRICTED,
        provenance={"test": True},
    )
    db.flush()

    existing_keys = {
        item.capability.key for item in employee.my_profile(emp, db).items if item.claim
    }
    add_cap = next(
        c
        for c in employee.capability_dictionary(emp, db).data
        if c.key not in existing_keys
    )
    add_level = (add_cap.level_rubric or {}).get("levels", [{"key": "routine"}])[0][
        "key"
    ]

    draft = employee.save_draft(
        emp,
        db,
        None,
        [
            ItemInput(
                op="modify",
                capability_key="backend_api",
                statement="独立设计高可用网关与熔断机制",
                level="routine",
                owner_statement="仅本人与经理可见的自述",
                evidence_ids=[evidence.id],
            ),
            ItemInput(
                op="add",
                capability_key=add_cap.key,
                statement="带教两名初级工程师完成核心模块交付",
                level=add_level,
                objection="异议说明文本",
                evidence_ids=[evidence.id],
            ),
        ],
        "web",
    )
    submitted = employee.submit(emp, db, draft.id, draft.revision, "web")
    db.commit()

    by_key = {item.capability.key: item for item in submitted.items}
    review_service.decide(
        mgr,
        db,
        submitted.id,
        submitted.revision,
        [
            DecisionInput(
                item_id=by_key["backend_api"].id,
                decision=ItemDecision.APPROVED,
                reason="网关设计方案扎实，同意升级",
            ),
            DecisionInput(
                item_id=by_key[add_cap.key].id,
                decision=ItemDecision.REJECTED,
                reason="请补充具体的带教评审记录",
            ),
        ],
        comment="整体表现良好，请补充带教材料后重提",
    )
    db.commit()

    inbox_res = client.get(f"{url}/me/inbox", headers=auth["employee"])
    assert inbox_res.status_code == 200
    assert secret_evidence_text not in inbox_res.text

    decided_item = next(
        row
        for row in inbox_res.json()["data"]
        if row["kind"] == "decided" and row["request_id"] == str(submitted.id)
    )
    detail_res = client.get(
        f"{url}/me/inbox/{decided_item['id']}", headers=auth["employee"]
    )
    assert detail_res.status_code == 200
    body_text = detail_res.text
    assert secret_evidence_text not in body_text
    assert "仅本人与经理可见的自述" not in body_text
    assert "异议说明文本" not in body_text

    detail = detail_res.json()["profile_request"]
    assert detail is not None
    assert detail["decision_comment"] == "整体表现良好，请补充带教材料后重提"
    assert detail["decided_at"] is not None
    assert detail["reviewer_name"] is not None

    items_by_name = {i["capability_name"]: i for i in detail["items"]}
    backend_item = items_by_name[by_key["backend_api"].capability.name]
    assert backend_item["decision"] == "approved"
    assert backend_item["decision_reason"] == "网关设计方案扎实，同意升级"
    assert backend_item["before"] is not None
    assert backend_item["before"]["statement"]
    assert backend_item["after"]["statement"] == "独立设计高可用网关与熔断机制"
    assert backend_item["after"]["assessment_status"] == "confirmed"

    mentoring_item = items_by_name[by_key[add_cap.key].capability.name]
    assert mentoring_item["decision"] == "rejected"
    assert mentoring_item["decision_reason"] == "请补充具体的带教评审记录"
    assert mentoring_item["before"] is None
    assert mentoring_item["after"]["statement"] == "带教两名初级工程师完成核心模块交付"

    returned_notice = next(
        row
        for row in inbox_res.json()["data"]
        if row["kind"] == "status_changed" and "被拒绝" in row["message"]
    )
    returned_detail = client.get(
        f"{url}/me/inbox/{returned_notice['id']}", headers=auth["employee"]
    )
    assert returned_detail.status_code == 200
    returned_profile = returned_detail.json()["profile_request"]
    assert returned_profile["decided_at"] is not None
    assert returned_profile["items"][0]["decision"] == "rejected"
    assert returned_profile["items"][0]["decision_reason"] == "请补充具体的带教评审记录"

    # Cross-user inbox detail access is rejected.
    assert (
        client.get(
            f"{url}/me/inbox/{decided_item['id']}", headers=auth["admin"]
        ).status_code
        == 404
    )

    # Admin without restricted access to E02 cannot read restricted fields even if holding a request link.
    admin = actor(db, subject.org_id, "admin@demo.example.com")
    admin_notice = InboxItem(
        org_id=subject.org_id,
        recipient_user_id=admin.user_id,
        kind=InboxKind.STATUS_CHANGED,
        request_id=submitted.id,
        message="合成关联通知",
    )
    add_item(db, admin_notice)
    db.commit()
    admin_detail = client.get(
        f"{url}/me/inbox/{admin_notice.id}", headers=auth["admin"]
    )
    assert admin_detail.status_code == 200
    redacted = admin_detail.json()["profile_request"]
    assert redacted["decision_comment"] is None
    assert redacted["reviewer_name"] is None
    redacted_by_name = {i["capability_name"]: i for i in redacted["items"]}
    assert list(redacted_by_name) == [by_key["backend_api"].capability.name]
    assert (
        redacted_by_name[by_key["backend_api"].capability.name]["decision_reason"]
        is None
    )
    assert by_key[add_cap.key].capability.name not in admin_detail.text
    assert "请补充具体的带教评审记录" not in admin_detail.text
    assert "带教两名初级工程师完成核心模块交付" not in admin_detail.text


@pytest.fixture
def capacity_demo(demo: tuple, db: Session) -> Generator[tuple]:
    yield demo
    db.rollback()
    org_id = demo[1]["E01"].org_id
    for model in (
        InboxItem,
        CapacityWorkloadRequest,
        CapacityWeekForecast,
        CapacityWeek,
        CapacitySetting,
    ):
        db.execute(delete(model).where(model.org_id == org_id))
    db.commit()


def test_capacity_workload_inbox_details(
    capacity_demo: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity_demo
    e02 = employees["E02"]
    mgr_emp = employees["E01"]
    mgr_user_id = db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == e02.org_id, OrgMembership.employee_id == mgr_emp.id
        )
    ).one()

    db.add(
        CapacitySetting(org_id=e02.org_id, enabled=True, updated_by_user_id=mgr_user_id)
    )
    monday = this_week(db, e02.org_id)
    db.add(
        CapacityWeek(
            org_id=e02.org_id,
            employee_id=e02.id,
            week_start=monday,
            other_percent=30,
            confirmed_by_user_id=mgr_user_id,
        )
    )
    db.commit()

    wl_req = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=auth["employee"],
        json={
            "requested_percent": 65,
            "reason": "支撑临时专项评审",
            "start_week": monday.isoformat(),
            "end_week": monday.isoformat(),
        },
    )
    assert wl_req.status_code == 200, wl_req.text
    wl_id = wl_req.json()["id"]

    wl_decide = client.post(
        f"{url}/capacity/workload-requests/{wl_id}/decision",
        headers=auth["manager"],
        json={"approve": True, "note": "专项期同意调整至 65%"},
    )
    assert wl_decide.status_code == 200, wl_decide.text

    inbox = client.get(f"{url}/me/inbox", headers=auth["employee"]).json()["data"]
    wl_notice = next(row for row in inbox if row["workload_request_id"] == wl_id)

    wl_detail = client.get(
        f"{url}/me/inbox/{wl_notice['id']}", headers=auth["employee"]
    ).json()["workload_request"]
    assert wl_detail["status"] == CapacityRequestStatus.APPROVED
    assert wl_detail["before_percent"] == 30
    assert wl_detail["requested_percent"] == 65
    assert wl_detail["reason"] == "支撑临时专项评审"
    assert wl_detail["decision_note"] == "专项期同意调整至 65%"
    assert wl_detail["decided_at"] is not None
    assert wl_detail["reviewer_name"] is not None

    # Another user cannot read E02's capacity inbox detail.
    assert (
        client.get(
            f"{url}/me/inbox/{UUID(wl_notice['id'])}", headers=auth["manager"]
        ).status_code
        == 404
    )


@pytest.mark.parametrize("approve", [True, False], ids=["approved", "returned"])
def test_workload_todo_is_linked_then_closed_nere2806(
    capacity_demo: tuple, db: Session, client: TestClient, approve: bool
) -> None:
    url, employees, auth = capacity_demo
    e02 = employees["E02"]
    mgr_user_id = db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == e02.org_id,
            OrgMembership.employee_id == employees["E01"].id,
        )
    ).one()
    monday = this_week(db, e02.org_id)
    db.add(
        CapacitySetting(org_id=e02.org_id, enabled=True, updated_by_user_id=mgr_user_id)
    )
    db.add(
        CapacityWeek(
            org_id=e02.org_id,
            employee_id=e02.id,
            week_start=monday,
            other_percent=30,
            confirmed_by_user_id=mgr_user_id,
        )
    )
    db.commit()
    created = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=auth["employee"],
        json={
            "requested_percent": 65,
            "reason": "支撑临时专项评审",
            "start_week": monday.isoformat(),
            "end_week": monday.isoformat(),
        },
    )
    assert created.status_code == 200, created.text
    wl_id = created.json()["id"]

    def todos() -> list[dict]:
        got = client.get(
            f"{url}/me/inbox", headers=auth["manager"], params={"pending_only": True}
        ).json()["data"]
        return [r for r in got if r["target_type"] == "reviews_workload"]

    (todo,) = todos()
    assert todo["workload_request_id"] == wl_id and todo["done_at"] is None
    detail = client.get(f"{url}/me/inbox/{todo['id']}", headers=auth["manager"]).json()
    assert detail["workload_request"]["request_id"] == wl_id
    assert detail["workload_request"]["status"] == "pending"

    # A pre-upgrade reminder has no link: it must never join the pending track.
    legacy = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=mgr_user_id,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.REVIEWS_WORKLOAD,
        message=f"有负荷调整申请等你审批（周次 {monday} 至 {monday}）。",
    )
    db.add(legacy)
    db.commit()
    assert [r["id"] for r in todos()] == [todo["id"]]
    decided = client.post(
        f"{url}/capacity/workload-requests/{wl_id}/decision",
        headers=auth["manager"],
        json={"approve": approve, "note": "专项期调整"},
    )
    assert decided.status_code == 200, decided.text
    assert todos() == []
    # ...yet it stays an open action, so notification-only bulk reads skip it.
    notices = client.get(
        f"{url}/me/inbox", headers=auth["manager"], params={"notifications_only": True}
    ).json()["data"]
    assert str(legacy.id) not in {r["id"] for r in notices}
    db.expire_all()
    closed = db.get(InboxItem, UUID(todo["id"]))
    assert closed is not None and closed.done_at is not None and closed.read_at
    # The employee's result notice stays a plain notification, not a closed to-do.
    result = [
        r
        for r in client.get(f"{url}/me/inbox", headers=auth["employee"]).json()["data"]
        if r["workload_request_id"] == wl_id
    ]
    assert result and all(r["done_at"] is None for r in result)


def test_d060_inbox_detail_revoked_permissions_and_isolation(
    db: Session, client: TestClient
) -> None:
    org = Organization(slug=str(uuid4()), name="合成收件箱权限收回企业")
    foreign = Organization(slug=str(uuid4()), name="合成收件箱外部企业")
    db.add_all([org, foreign])
    db.flush()

    dept_open = Department(org_id=org.id, name="待管辖部门")
    dept_managed = Department(org_id=org.id, name="已管辖部门")
    db.add_all([dept_open, dept_managed])
    db.flush()

    users: dict[str, User] = {}
    members: dict[str, OrgMembership] = {}
    people: dict[str, Employee] = {}
    auth: dict[str, dict[str, str]] = {}

    try:
        for role_name in ("admin", "emp", "mgr", "delegate", "foreign_admin"):
            user = User(
                username=f"{uuid4()}@example.com",
                hashed_password=get_password_hash("synthetic-password-2026"),
                full_name=f"合成_{role_name}",
            )
            db.add(user)
            db.flush()
            users[role_name] = user
            target_org = foreign if role_name == "foreign_admin" else org
            emp_row = None
            if role_name not in ("admin", "foreign_admin"):
                emp_row = Employee(
                    org_id=target_org.id,
                    employee_code=role_name.upper(),
                    display_name=f"合成员工_{role_name}",
                    work_email=user.username,
                    department_id=(
                        dept_open.id if role_name == "emp" else dept_managed.id
                    ),
                )
                db.add(emp_row)
                db.flush()
                people[role_name] = emp_row
            member = OrgMembership(
                org_id=target_org.id,
                user_id=user.id,
                employee_id=emp_row.id if emp_row else None,
            )
            db.add(member)
            db.flush()
            members[role_name] = member
            if role_name in ("admin", "foreign_admin"):
                db.add(
                    RoleGrant(
                        org_id=target_org.id,
                        membership_id=member.id,
                        role=Role.ORG_ADMIN,
                    )
                )
            elif role_name == "mgr":
                db.add(
                    RoleGrant(
                        org_id=org.id,
                        membership_id=member.id,
                        role=Role.DEPT_MANAGER,
                        department_id=dept_managed.id,
                    )
                )
            db.flush()
            auth[role_name] = {
                "Authorization": f"Bearer {create_access_token(user.id, expires_delta=timedelta(minutes=30))}"
            }

        admin_principal = get_org_principal(org.id, users["admin"], db)
        save_version(
            db,
            admin_principal,
            expected_version=0,
            definitions=[
                DictionaryDefinition(
                    key="d060_skill",
                    name="合成未发布专项能力",
                    category="测试",
                    description="权限收回验证",
                    level_rubric={
                        "levels": [
                            {"key": "l1", "label": "L1 基础", "description": "基础"},
                            {"key": "l2", "label": "L2 熟练", "description": "熟练"},
                        ]
                    },
                )
            ],
        )
        emp_principal = get_org_principal(org.id, users["emp"], db)
        draft = employee.save_draft(
            emp_principal,
            db,
            None,
            [
                ItemInput(
                    op="add",
                    capability_key="d060_skill",
                    statement="合成未发布陈述_D060",
                    level="l2",
                )
            ],
            "web",
        )
        submitted = employee.submit(emp_principal, db, draft.id, draft.revision, "web")
        db.commit()

        org_url = f"/api/v1/orgs/{org.id}"
        # Admin initially receives REVIEW_REQUESTED as fallback reviewer when dept_open has no manager.
        admin_inbox = client.get(f"{org_url}/me/inbox", headers=auth["admin"]).json()[
            "data"
        ]
        admin_notice = next(
            row
            for row in admin_inbox
            if row["kind"] == "review_requested"
            and row["request_id"] == str(submitted.id)
        )
        while_eligible = client.get(
            f"{org_url}/me/inbox/{admin_notice['id']}", headers=auth["admin"]
        )
        assert while_eligible.status_code == 200
        assert while_eligible.json()["profile_request"] is not None
        assert (
            while_eligible.json()["profile_request"]["items"][0]["after"]["level"]
            == "l2"
        )

        # Employee transfers to dept_managed; admin loses review eligibility and has no dept management.
        people["emp"].department_id = dept_managed.id
        db.add(people["emp"])
        db.flush()
        # Activate an auto-delegate for mgr via ReportingLine so we can verify access and revocation.
        mgr_principal = get_org_principal(org.id, users["mgr"], db)
        line = ReportingLine(
            org_id=org.id,
            employee_id=people["mgr"].id,
            manager_employee_id=people["delegate"].id,
        )
        db.add(line)
        db.flush()
        delegate_notice = InboxItem(
            org_id=org.id,
            recipient_user_id=users["delegate"].id,
            kind=InboxKind.REVIEW_REQUESTED,
            request_id=submitted.id,
            message="有新的画像请求待审批",
        )
        add_item(db, delegate_notice)
        mgr_notice = InboxItem(
            org_id=org.id,
            recipient_user_id=users["mgr"].id,
            kind=InboxKind.REVIEW_REQUESTED,
            request_id=submitted.id,
            message="有新的画像请求待审批",
        )
        add_item(db, mgr_notice)
        db.commit()

        # 1) Admin without approval eligibility or dept management only gets summary.
        revoked_admin = client.get(
            f"{org_url}/me/inbox/{admin_notice['id']}", headers=auth["admin"]
        )
        assert revoked_admin.status_code == 200
        assert revoked_admin.json()["item"]["id"] == admin_notice["id"]
        assert revoked_admin.json()["item"]["message"] == "有新的画像请求待审批"
        assert revoked_admin.json()["profile_request"] is None
        assert "合成未发布专项能力" not in revoked_admin.text
        assert "合成未发布陈述_D060" not in revoked_admin.text
        assert '"l2"' not in revoked_admin.text

        # Admin can still mark the summary notice as read.
        marked = client.post(
            f"{org_url}/me/inbox/{admin_notice['id']}/read", headers=auth["admin"]
        )
        assert marked.status_code == 200
        assert marked.json()["read_at"] is not None

        # 2) Active delegate and current dept manager and owner can still see full details.
        for role_key, notice_id in (
            ("delegate", delegate_notice.id),
            ("mgr", mgr_notice.id),
        ):
            allowed_res = client.get(
                f"{org_url}/me/inbox/{notice_id}", headers=auth[role_key]
            )
            assert allowed_res.status_code == 200
            detail = allowed_res.json()["profile_request"]
            assert detail is not None
            assert detail["items"][0]["capability_name"] == "合成未发布专项能力"
            assert detail["items"][0]["after"]["level"] == "l2"
            assert detail["items"][0]["after"]["statement"] == "合成未发布陈述_D060"

        # 3) End reporting line -> delegate loses detail access and only gets summary.
        line.valid_to = utc_now()
        db.add(line)
        db.commit()
        revoked_delegate = client.get(
            f"{org_url}/me/inbox/{delegate_notice.id}", headers=auth["delegate"]
        )
        assert revoked_delegate.status_code == 200
        assert revoked_delegate.json()["item"]["message"] == "有新的画像请求待审批"
        assert revoked_delegate.json()["profile_request"] is None

        # 4) Manager rejects request -> owner and manager still see full detail, admin still only gets summary.
        review_service.decide(
            mgr_principal,
            db,
            submitted.id,
            submitted.revision,
            [
                DecisionInput(
                    item_id=submitted.items[0].id,
                    decision=ItemDecision.REJECTED,
                    reason="合成退回理由_D060",
                )
            ],
            comment="合成审批总评_D060",
        )
        db.commit()

        emp_inbox = client.get(f"{org_url}/me/inbox", headers=auth["emp"]).json()[
            "data"
        ]
        emp_decided = next(
            row
            for row in emp_inbox
            if row["kind"] == "decided" and row["request_id"] == str(submitted.id)
        )
        for role_key, notice_id in (
            ("emp", emp_decided["id"]),
            ("mgr", mgr_notice.id),
        ):
            res = client.get(f"{org_url}/me/inbox/{notice_id}", headers=auth[role_key])
            assert res.status_code == 200
            assert res.json()["profile_request"] is not None
            assert (
                res.json()["profile_request"]["items"][0]["decision_reason"]
                == "合成退回理由_D060"
            )

        admin_after_reject = client.get(
            f"{org_url}/me/inbox/{admin_notice['id']}", headers=auth["admin"]
        )
        assert admin_after_reject.status_code == 200
        assert admin_after_reject.json()["profile_request"] is None
        assert "合成退回理由_D060" not in admin_after_reject.text
        assert "合成审批总评_D060" not in admin_after_reject.text

        # 5) Former dept manager (not org_admin) loses DEPT_MANAGER grant -> gets summary only even for published items.
        approved_draft = employee.save_draft(
            emp_principal,
            db,
            None,
            [
                ItemInput(
                    op="add",
                    capability_key="d060_skill",
                    statement="合成已批准陈述_D060",
                    level="l1",
                )
            ],
            "web",
        )
        approved_req = employee.submit(
            emp_principal, db, approved_draft.id, approved_draft.revision, "web"
        )
        db.flush()
        mgr_approved_notice = InboxItem(
            org_id=org.id,
            recipient_user_id=users["mgr"].id,
            kind=InboxKind.REVIEW_REQUESTED,
            request_id=approved_req.id,
            message="有新的画像请求待审批",
        )
        add_item(db, mgr_approved_notice)
        review_service.decide(
            mgr_principal,
            db,
            approved_req.id,
            approved_req.revision,
            [
                DecisionInput(
                    item_id=approved_req.items[0].id,
                    decision=ItemDecision.APPROVED,
                    reason="同意发布",
                )
            ],
        )
        mgr_grant = db.exec(
            select(RoleGrant).where(
                RoleGrant.org_id == org.id,
                RoleGrant.membership_id == members["mgr"].id,
                RoleGrant.role == Role.DEPT_MANAGER,
            )
        ).one()
        db.delete(mgr_grant)
        db.commit()

        revoked_mgr = client.get(
            f"{org_url}/me/inbox/{mgr_approved_notice.id}", headers=auth["mgr"]
        )
        assert revoked_mgr.status_code == 200
        assert revoked_mgr.json()["item"]["message"] == "有新的画像请求待审批"
        assert revoked_mgr.json()["profile_request"] is None
        emp_approved_inbox = client.get(
            f"{org_url}/me/inbox", headers=auth["emp"]
        ).json()["data"]
        emp_approved_notice = next(
            row
            for row in emp_approved_inbox
            if row["kind"] == "decided" and row["request_id"] == str(approved_req.id)
        )
        emp_approved_detail = client.get(
            f"{org_url}/me/inbox/{emp_approved_notice['id']}", headers=auth["emp"]
        )
        assert emp_approved_detail.status_code == 200
        assert (
            emp_approved_detail.json()["profile_request"]["items"][0]["after"][
                "statement"
            ]
            == "合成已批准陈述_D060"
        )

        # 6) Cross-org isolation: foreign admin cannot access org's inbox detail.
        assert (
            client.get(
                f"{org_url}/me/inbox/{admin_notice['id']}",
                headers=auth["foreign_admin"],
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/orgs/{foreign.id}/me/inbox/{admin_notice['id']}",
                headers=auth["foreign_admin"],
            ).status_code
            == 404
        )
    finally:
        db.rollback()
        delete_test_organization(db, org.id)
        delete_test_organization(db, foreign.id)
        for user in users.values():
            db.delete(user)
        db.commit()


def test_historical_extension_link_degrades_gracefully_without_retired_table_queries(
    capacity_demo: tuple, db: Session, client: TestClient
) -> None:
    from sqlalchemy import event

    url, employees, auth = capacity_demo
    e02 = employees["E02"]
    e02_user_id = db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == e02.org_id, OrgMembership.employee_id == e02.id
        )
    ).one()
    legacy_ext_id = uuid4()

    archived_receipt = InboxItem(
        org_id=e02.org_id,
        recipient_employee_id=e02.id,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.CAPACITY_OUTGOING,
        target_id=legacy_ext_id,
        message="历史延期申请回执",
    )
    archived_pending = InboxItem(
        org_id=e02.org_id,
        recipient_employee_id=e02.id,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.REVIEWS_WORKLOAD,
        message="有延期申请等你审批（架构评审，申请延至 2026-01-16）。请前往「待审批 → 负荷与延期」处理。",
        message_en="You have an extension request awaiting approval (Architecture, requested until 2026-01-16). Handle it in Approvals -> Workload & Extensions.",
    )
    archived_approved = InboxItem(
        org_id=e02.org_id,
        recipient_employee_id=e02.id,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.CAPACITY,
        message="延期申请已同意（架构评审，新完成日期 2026-01-16）。请前往「我的负荷」核对。",
        message_en="Your extension request was approved (Architecture, new due date 2026-01-16). Check My Workload.",
    )
    archived_returned = InboxItem(
        org_id=e02.org_id,
        recipient_employee_id=e02.id,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.CAPACITY,
        message="延期申请已退回（架构评审，申请延至 2026-01-16）。请前往「我的负荷」查看。退回说明：需先完成里程碑",
        message_en="Your extension request was returned (Architecture, requested until 2026-01-16). Check My Workload. Return note: finish milestone first",
    )
    unlinked_receipt = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=e02_user_id,
        kind=InboxKind.CAPACITY,
        message="员工 张三 的延期申请（2026-01-16）已由上级 李四 代为审批",
    )
    archived_items = [
        archived_receipt,
        archived_pending,
        archived_approved,
        archived_returned,
    ]
    for notice in [*archived_items, unlinked_receipt]:
        add_item(db, notice)
    db.commit()

    statements: list[str] = []

    def record_sql(*args: object) -> None:
        statements.append(str(args[2]))

    event.listen(db.get_bind(), "before_cursor_execute", record_sql)
    try:
        en_archived_msg = EN_CATALOG[ARCHIVED_EXTENSION_NOTICE_MESSAGE]
        en_redacted_msg = EN_CATALOG[REDACTED_EXTENSION_RECEIPT_MESSAGE]
        for locale, expected_archived, expected_unlinked in (
            (
                "zh-CN",
                ARCHIVED_EXTENSION_NOTICE_MESSAGE,
                REDACTED_EXTENSION_RECEIPT_MESSAGE,
            ),
            ("en", en_archived_msg, en_redacted_msg),
        ):
            hdr = {**auth["employee"], "Accept-Language": locale}
            listed = client.get(f"{url}/me/inbox", headers=hdr)
            assert listed.status_code == 200, listed.text
            listed_rows = listed.json()["data"]

            for item in archived_items:
                row = next(r for r in listed_rows if r["id"] == str(item.id))
                assert "extension_request_id" not in row
                assert row["target_type"] == "capacity"
                assert row["target_id"] is None
                assert row["message"] == expected_archived
                assert "已由上级代为审批" not in row["message"]
                assert "reviewed on your behalf" not in row["message"]

                detail = client.get(f"{url}/me/inbox/{item.id}", headers=hdr)
                assert detail.status_code == 200, detail.text
                detail_json = detail.json()
                assert "extension_request" not in detail_json
                assert "extension_request_id" not in detail_json["item"]
                assert detail_json["item"]["target_type"] == "capacity"
                assert detail_json["item"]["target_id"] is None
                assert detail_json["item"]["message"] == expected_archived

                marked = client.post(f"{url}/me/inbox/{item.id}/read", headers=hdr)
                assert marked.status_code == 200, marked.text
                marked_json = marked.json()
                assert "extension_request_id" not in marked_json
                assert marked_json["target_type"] == "capacity"
                assert marked_json["target_id"] is None
                assert marked_json["message"] == expected_archived

            unlinked_row = next(
                r for r in listed_rows if r["id"] == str(unlinked_receipt.id)
            )
            assert "extension_request_id" not in unlinked_row
            assert unlinked_row["target_type"] == "capacity"
            assert unlinked_row["target_id"] is None
            assert unlinked_row["message"] == expected_unlinked
            unlinked_detail = client.get(
                f"{url}/me/inbox/{unlinked_receipt.id}", headers=hdr
            )
            assert unlinked_detail.status_code == 200, unlinked_detail.text
            unlinked_detail_json = unlinked_detail.json()
            assert "extension_request" not in unlinked_detail_json
            assert "extension_request_id" not in unlinked_detail_json["item"]
            assert unlinked_detail_json["item"]["target_type"] == "capacity"
            assert unlinked_detail_json["item"]["target_id"] is None
            assert unlinked_detail_json["item"]["message"] == expected_unlinked

            unlinked_marked = client.post(
                f"{url}/me/inbox/{unlinked_receipt.id}/read", headers=hdr
            )
            assert unlinked_marked.status_code == 200, unlinked_marked.text
            unlinked_marked_json = unlinked_marked.json()
            assert "extension_request_id" not in unlinked_marked_json
            assert unlinked_marked_json["target_type"] == "capacity"
            assert unlinked_marked_json["target_id"] is None
            assert unlinked_marked_json["message"] == expected_unlinked
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record_sql)
        db.rollback()
        db.execute(
            text("DELETE FROM inbox_item WHERE id IN (:id1, :id2, :id3, :id4, :id5)"),
            {
                "id1": archived_receipt.id,
                "id2": archived_pending.id,
                "id3": archived_approved.id,
                "id4": archived_returned.id,
                "id5": unlinked_receipt.id,
            },
        )
        db.commit()

    assert not any(
        "capacity_extension_request" in sql
        or "capacity_assignment" in sql
        or "capacity_demand" in sql
        for sql in statements
    )


def test_inbox_target_migration_roundtrip(migration_engine: Engine) -> None:
    previous = "e57a1b2c3d4f"
    target = "e58a1b2c3d4f"
    for action, revision in [
        ("downgrade", previous),
        ("upgrade", target),
        ("downgrade", previous),
        ("upgrade", target),
    ]:
        migrate(migration_engine, action, revision)
        cols = {c["name"] for c in inspect(migration_engine).get_columns("inbox_item")}
        assert ({"target_type", "target_id"} <= cols) == (action == "upgrade")
    migrate(migration_engine, "upgrade", "head")
    backend_dir = Path(__file__).resolve().parents[3]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "app/alembic"))
    config.attributes["configure_logger"] = False
    with migration_engine.connect() as connection:
        config.attributes["connection"] = connection
        command.check(config)
        assert (
            connection.execute(
                text("SELECT count(*) FROM alembic_version")
            ).scalar_one()
            == 1
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    (
        "kind",
        "message",
        "stored_type",
        "stored_id",
        "wl_id",
        "redacted",
        "expected_type",
        "has_target_id",
    ),
    [
        (
            InboxKind.CAPACITY,
            "Arbitrary changed copy",
            InboxTargetType.REVIEWS_BORROW.value,
            UUID("00000000-0000-0000-0000-000000000011"),
            None,
            False,
            InboxTargetType.REVIEWS_BORROW,
            True,
        ),
        (
            InboxKind.CAPACITY,
            "New collaboration demand received\n/capacity?tab=incoming&demand=00000000-0000-0000-0000-000000000022",
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY_INCOMING,
            True,
        ),
        (
            InboxKind.CAPACITY,
            "Plan status\n/capacity?tab=incoming&demand=00000000-0000-0000-0000-000000000022&plans=1",
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY_PLANS,
            True,
        ),
        (
            InboxKind.CAPACITY,
            "Tracking\n/capacity?tab=borrows",
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY_BORROWS,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "You have a workload adjustment request awaiting approval",
            None,
            None,
            None,
            False,
            InboxTargetType.REVIEWS_WORKLOAD,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "Borrow request (Delivery, 2026-12-01 to 2026-12-10)",
            None,
            None,
            None,
            False,
            InboxTargetType.REVIEWS_BORROW,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "收到新的协作需求",
            None,
            None,
            None,
            False,
            InboxTargetType.REVIEWS_DEMAND,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "协作需求已收到答复",
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY_OUTGOING,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "Alice recorded leave (2026-12-01 to 2026-12-03).",
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY_TEAM,
            False,
        ),
        (
            InboxKind.ADMIN_TODOS,
            "You have 3 admin to-dos",
            None,
            None,
            None,
            False,
            InboxTargetType.ASSISTANT_ADMIN,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "Secret extension receipt",
            InboxTargetType.CAPACITY_OUTGOING.value,
            UUID("00000000-0000-0000-0000-000000000033"),
            None,
            True,
            InboxTargetType.CAPACITY,
            False,
        ),
        (
            InboxKind.PROFILE_EDITED,
            "Profile updated",
            None,
            None,
            None,
            False,
            None,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "Historical notice\n/capacity?tab=incoming&demand=" + "-" * 36,
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY,
            False,
        ),
        (
            InboxKind.CAPACITY,
            "Legacy valid\n/capacity?tab=incoming&demand=00000000-0000-0000-0000-0000000000aa",
            None,
            None,
            None,
            False,
            InboxTargetType.CAPACITY_INCOMING,
            True,
        ),
        (
            InboxKind.CAPACITY,
            "你有新的协作方案待确认或审批，请前往「协作工作台」处理。",
            InboxTargetType.COLLAB_PATCH.value,
            UUID("00000000-0000-0000-0000-0000000000bb"),
            None,
            False,
            InboxTargetType.COLLAB_PATCH,
            True,
        ),
    ],
)
def test_resolve_target_structured_and_legacy(
    kind: InboxKind,
    message: str,
    stored_type: str | None,
    stored_id: UUID | None,
    wl_id: UUID | None,
    redacted: bool,
    expected_type: InboxTargetType | None,
    has_target_id: bool,
) -> None:
    item = InboxItem(
        org_id=uuid4(),
        recipient_user_id=uuid4(),
        kind=kind,
        target_type=stored_type,
        target_id=stored_id,
        message=message,
    )
    resolved_type, resolved_id = _resolve_target(item, wl_id, redacted=redacted)
    assert resolved_type == expected_type
    assert (resolved_id is not None) == has_target_id
    if "00000000-0000-0000-0000-0000000000aa" in message:
        assert resolved_id == UUID("00000000-0000-0000-0000-0000000000aa")


def test_structured_inbox_targets_bilingual_and_legacy_fallback(
    capacity_demo: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity_demo
    e02 = employees["E02"]
    mgr_emp = employees["E01"]
    mgr_user_id = db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == e02.org_id, OrgMembership.employee_id == mgr_emp.id
        )
    ).one()
    db.add(
        CapacitySetting(org_id=e02.org_id, enabled=True, updated_by_user_id=mgr_user_id)
    )
    monday = this_week(db, e02.org_id)
    db.add(
        CapacityWeek(
            org_id=e02.org_id,
            employee_id=e02.id,
            week_start=monday,
            other_percent=20,
            confirmed_by_user_id=mgr_user_id,
        )
    )
    # Historical DB rows with no target_type/target_id stored (including malformed demand ID).
    legacy_item = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=mgr_user_id,
        kind=InboxKind.CAPACITY,
        message="收到新的协作需求",
    )
    malformed_legacy = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=mgr_user_id,
        kind=InboxKind.CAPACITY,
        message="Historical notice\n/capacity?tab=incoming&demand=" + "-" * 36,
    )
    add_item(db, legacy_item)
    add_item(db, malformed_legacy)
    db.commit()

    wl_res = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=auth["employee"],
        json={
            "requested_percent": 55,
            "reason": "专项支持",
            "start_week": monday.isoformat(),
            "end_week": monday.isoformat(),
        },
    )
    assert wl_res.status_code == 200

    # Verify MembershipPublic.can_review for plain employee vs manager.
    emp_memberships = client.get(
        "/api/v1/me/memberships", headers=auth["employee"]
    ).json()
    mgr_memberships = client.get(
        "/api/v1/me/memberships", headers=auth["manager"]
    ).json()
    assert emp_memberships[0]["can_review"] is False
    assert mgr_memberships[0]["can_review"] is True

    # Verify structured targets stay identical across zh-CN and en locales.
    zh_rows = client.get(
        f"{url}/me/inbox",
        headers={**auth["manager"], "Accept-Language": "zh-CN"},
    ).json()["data"]
    en_rows = client.get(
        f"{url}/me/inbox",
        headers={**auth["manager"], "Accept-Language": "en"},
    ).json()["data"]
    assert [r["target_type"] for r in zh_rows] == [r["target_type"] for r in en_rows]
    assert [r["target_id"] for r in zh_rows] == [r["target_id"] for r in en_rows]
    assert any(
        r["id"] == str(legacy_item.id) and r["target_type"] == "reviews_demand"
        for r in en_rows
    )
    assert any(
        r["id"] == str(malformed_legacy.id)
        and r["target_type"] == "capacity"
        and r["target_id"] is None
        for r in en_rows
    )
    assert sum(1 for r in en_rows if r["target_type"] == "reviews_workload") >= 1


def test_collab_patch_inbox_goal_lookup_and_tenant_isolation(
    capacity_demo: tuple, db: Session, client: TestClient
) -> None:
    from app.domains.collab import models as cm

    url, employees, auth = capacity_demo
    e02 = employees["E02"]
    mgr_emp = employees["E01"]
    mgr_uid = db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == e02.org_id, OrgMembership.employee_id == mgr_emp.id
        )
    ).one()
    other_org = Organization(slug=f"other-ib-{uuid4().hex[:6]}", name="Other")
    other_user = User(
        username=f"other-{uuid4().hex[:6]}@t.local",
        email=f"other-{uuid4().hex[:6]}@t.local",
        hashed_password="x",
    )
    db.add_all([other_org, other_user])
    db.flush()
    db.add(OrgMembership(org_id=other_org.id, user_id=other_user.id))
    db.flush()
    goal = cm.CollabGoal(
        org_id=e02.org_id,
        title="Target Goal",
        target_start=date(2026, 12, 7),
        target_end=date(2026, 12, 14),
        owner_user_id=mgr_uid,
    )
    other_goal = cm.CollabGoal(
        org_id=other_org.id,
        title="Foreign Goal",
        target_start=date(2026, 12, 7),
        target_end=date(2026, 12, 14),
        owner_user_id=other_user.id,
    )
    db.add_all([goal, other_goal])
    db.flush()
    p_goal = cm.CollabPatch(
        org_id=e02.org_id,
        goal_id=goal.id,
        kind=cm.PatchKind.PROPOSE,
        status=cm.PatchStatus.PENDING,
        proposed_by_user_id=mgr_uid,
    )
    p_draft = cm.CollabPatch(
        org_id=e02.org_id,
        goal_id=None,
        new_goal_payload={
            "title": "Draft",
            "target_start": "2026-12-07",
            "target_end": "2026-12-14",
        },
        kind=cm.PatchKind.PROPOSE,
        status=cm.PatchStatus.PENDING,
        proposed_by_user_id=mgr_uid,
    )
    p_foreign = cm.CollabPatch(
        org_id=other_org.id,
        goal_id=other_goal.id,
        kind=cm.PatchKind.PROPOSE,
        status=cm.PatchStatus.PENDING,
        proposed_by_user_id=other_user.id,
    )
    db.add_all([p_goal, p_draft, p_foreign])
    db.flush()
    it_goal = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=mgr_uid,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.COLLAB_PATCH,
        target_id=p_goal.id,
        message="你有新的协作方案待确认或审批，请前往「协作工作台」处理。",
    )
    it_draft = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=mgr_uid,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.COLLAB_PATCH,
        target_id=p_draft.id,
        message="你有新的协作方案待确认或审批，请前往「协作工作台」处理。",
    )
    it_cross = InboxItem(
        org_id=e02.org_id,
        recipient_user_id=mgr_uid,
        kind=InboxKind.CAPACITY,
        target_type=InboxTargetType.COLLAB_PATCH,
        target_id=p_foreign.id,
        message="cross tenant guard",
    )
    for it in (it_goal, it_draft, it_cross):
        add_item(db, it)
    db.commit()

    res = client.get(f"{url}/me/inbox?pending_only=true", headers=auth["manager"])
    assert res.status_code == 200
    by_id = {r["id"]: r for r in res.json()["data"]}
    assert by_id[str(it_goal.id)]["target_type"] == "collab_patch"
    assert by_id[str(it_goal.id)]["target_id"] == str(p_goal.id)
    assert by_id[str(it_goal.id)]["goal_id"] == str(goal.id)
    assert by_id[str(it_draft.id)]["target_id"] == str(p_draft.id)
    assert by_id[str(it_draft.id)]["goal_id"] is None
    assert by_id[str(it_cross.id)]["goal_id"] is None
    # No role can be projected for a proposer's own patch, a draft goal or a foreign org.
    for it in (it_goal, it_draft, it_cross):
        row = by_id[str(it.id)]
        assert (row["is_self_consent"], row["is_manager_approval"]) == (False, False)
