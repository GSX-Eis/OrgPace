from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.core.security import create_access_token
from app.domains.audit.models import AuditEvent
from app.domains.change_request import employee
from app.domains.change_request.models import (
    ChangeItem,
    ChangeItemEvidence,
    ItemDecision,
)
from app.domains.change_request.service import review_statuses
from app.domains.employee_tools import EMPLOYEE_TOOLS
from app.domains.evidence.models import Evidence
from app.domains.inbox.models import InboxItem
from app.domains.profile.models import ProfileClaim, ProfileVersion
from app.domains.review import appeal, service
from app.domains.review.appeal_schemas import ResolveAppealInput
from app.domains.review.models import ReviewAppeal
from app.models import User
from tests.api.routes.test_mcp import call, initialize, token_for
from tests.api.routes.test_reviews import actor, manager, pending, values
from tests.utils.migrations import migrate


def _seed_legacy_appeal(
    db: Session, owner: Principal, request_id: UUID, item_id: UUID, reason: str
) -> ReviewAppeal:
    row = ReviewAppeal(
        org_id=owner.org_id,
        request_id=request_id,
        item_id=item_id,
        employee_id=owner.employee_id,
        reason=reason,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.mark.parametrize("status", ["upheld", "reopened"])
def test_appeal_lifecycle(db: Session, demo: tuple, status: str) -> None:
    owner, request = pending(db, demo)
    reviewer = manager(db, demo)
    service.decide(
        reviewer,
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.commit()
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    before_claims = [
        c.model_dump()
        for c in db.exec(
            select(ProfileClaim).where(ProfileClaim.org_id == owner.org_id)
        ).all()
    ]
    before_versions = [
        v.model_dump()
        for v in db.exec(
            select(ProfileVersion).where(ProfileVersion.org_id == owner.org_id)
        ).all()
    ]
    evidence_count = len(
        db.exec(select(Evidence).where(Evidence.org_id == owner.org_id)).all()
    )
    row = _seed_legacy_appeal(
        db, owner, request.id, request.items[0].id, "合成申诉原因"
    )
    changed = db.get(ChangeItem, request.items[0].id)
    changed.objection = "合成员工反馈"
    db.commit()
    listed = appeal.list_disputes(admin, db, employee_id=owner.employee_id)
    assert [item.id for item in listed] == [row.id]
    # NERE-2819: the queue carries a read-only before/after diff and the employee feedback.
    target = db.get(ProfileClaim, changed.target_claim_id)
    assert (
        listed[0].before_level,
        listed[0].before_statement,
        listed[0].after_level,
        listed[0].after_statement,
        listed[0].employee_feedback,
    ) == (target.level, target.statement, "routine", "合成的更新判断", "合成员工反馈")
    assert not appeal.list_disputes(admin, db, employee_id=uuid4())
    assert (
        next(
            i
            for i in employee.my_profile(owner, db).items
            if i.capability.key == "backend_api"
        ).status
        == "disputed"
    )
    assert (
        review_statuses(db, owner.org_id, [owner.employee_id], {owner.employee_id})[
            owner.employee_id
        ]
        == "disputed"
    )
    assert appeal.read_appeal(reviewer, db, row.id).reason == "合成申诉原因"
    for outsider in [
        Principal.system_worker(owner.org_id),
        replace(owner, employee_id=demo[1]["E03"].id, user_id=uuid4()),
        replace(owner, org_id=uuid4()),
    ]:
        with pytest.raises(HTTPException) as error:
            appeal.read_appeal(outsider, db, row.id)
        assert error.value.status_code == 404
    with pytest.raises(HTTPException) as disabled:
        appeal.appeal_decision(owner, db, request.id, request.items[0].id, "再次申诉")
    assert disabled.value.status_code == 410
    result = appeal.resolve_appeal(
        admin, db, row.id, ResolveAppealInput(status=status, reason="合成处理说明")
    )
    db.commit()
    assert appeal.read_appeal(owner, db, row.id).resolution_note == "合成处理说明"
    assert not appeal.list_disputes(admin, db)
    assert (
        next(
            i
            for i in employee.my_profile(owner, db).items
            if i.capability.key == "backend_api"
        ).status
        != "disputed"
    )
    assert (
        review_statuses(db, owner.org_id, [owner.employee_id], {owner.employee_id})[
            owner.employee_id
        ]
        != "disputed"
    )
    assert before_claims == [
        c.model_dump()
        for c in db.exec(
            select(ProfileClaim).where(ProfileClaim.org_id == owner.org_id)
        ).all()
    ]
    assert before_versions == [
        v.model_dump()
        for v in db.exec(
            select(ProfileVersion).where(ProfileVersion.org_id == owner.org_id)
        ).all()
    ]
    assert evidence_count == len(
        db.exec(select(Evidence).where(Evidence.org_id == owner.org_id)).all()
    )
    assert any(
        "申诉已处理" in n.message
        for n in db.exec(
            select(InboxItem).where(
                InboxItem.org_id == owner.org_id,
                InboxItem.recipient_employee_id == owner.employee_id,
            )
        ).all()
    )
    with pytest.raises(HTTPException) as resolved:
        appeal.resolve_appeal(
            admin, db, row.id, ResolveAppealInput(status="upheld", reason="重复处理")
        )
    assert resolved.value.status_code == 409
    if result.draft_request_id:
        draft = next(
            r
            for r in employee.my_requests(owner, db, "all").data
            if r.id == result.draft_request_id
        )
        assert draft.parent_request_id == request.id and draft.status == "draft"
        assert draft.items[0].decision is None
        old_refs = db.exec(
            select(ChangeItemEvidence.evidence_id).where(
                ChangeItemEvidence.org_id == owner.org_id,
                ChangeItemEvidence.item_id == request.items[0].id,
            )
        ).all()
        new_refs = db.exec(
            select(ChangeItemEvidence.evidence_id).where(
                ChangeItemEvidence.org_id == owner.org_id,
                ChangeItemEvidence.item_id == draft.items[0].id,
            )
        ).all()
        assert set(old_refs) == set(new_refs)
        assert (
            employee.submit(owner, db, draft.id, draft.revision, "web").status
            == "pending_review"
        )


def test_evidence_only_appeal_preserves_claim_comparison_nere2819(
    db: Session, demo: tuple
) -> None:
    owner, request = pending(
        db,
        demo,
        items=[
            {
                "op": "attach_evidence",
                "capability_key": "backend_api",
                "statement": "补依据",
                "owner_statement": "合成补充依据",
            }
        ],
    )
    service.decide(
        manager(db, demo),
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.commit()
    _seed_legacy_appeal(db, owner, request.id, request.items[0].id, "合成申诉")
    item = db.get(ChangeItem, request.items[0].id)
    claim = db.get(ProfileClaim, item.target_claim_id)
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    [row] = appeal.list_disputes(admin, db, employee_id=owner.employee_id)
    expected = (claim.level, claim.statement)
    assert (row.before_level, row.before_statement) == expected
    assert (row.after_level, row.after_statement) == expected


@pytest.mark.usefixtures("enable_external_mcp")
def test_appeal_api_permissions_and_mcp(
    db: Session, demo: tuple, client: TestClient
) -> None:
    owner, request = pending(db, demo)
    base = f"/api/v1/orgs/{owner.org_id}/appeals"
    headers = demo[2]["employee"]
    before_passwords = {
        user.id: user.hashed_password for user in db.exec(select(User)).all()
    }
    args = {
        "request_id": str(request.id),
        "item_id": str(request.items[0].id),
        "reason": "合成申诉",
    }
    assert client.get(base, headers=headers).status_code == 403
    reviewer = manager(db, demo)
    service.decide(
        reviewer,
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.commit()
    before_appeals = len(db.exec(select(ReviewAppeal)).all())
    before_audits = len(
        db.exec(select(AuditEvent).where(AuditEvent.org_id == owner.org_id)).all()
    )
    before_inbox = len(
        db.exec(select(InboxItem).where(InboxItem.org_id == owner.org_id)).all()
    )
    disabled = client.post(base, headers=headers, json=args)
    assert disabled.status_code == 410
    assert disabled.json()["detail"] == "已取消被拒申诉流程，请修改后重新提交"
    outsider = actor(db, owner.org_id, "employee.algorithm@demo.example.com")
    other = {
        "Authorization": f"Bearer {create_access_token(outsider.user_id, expires_delta=timedelta(minutes=5))}"
    }
    assert client.post(base, headers=other, json=args).status_code == 410
    assert (
        client.post(
            base, headers=headers, json={**args, "item_id": str(uuid4())}
        ).status_code
        == 410
    )
    assert len(db.exec(select(ReviewAppeal)).all()) == before_appeals
    assert (
        len(db.exec(select(AuditEvent).where(AuditEvent.org_id == owner.org_id)).all())
        == before_audits
    )
    assert (
        len(db.exec(select(InboxItem).where(InboxItem.org_id == owner.org_id)).all())
        == before_inbox
    )
    assert not any(t.name == "appeal_decision" for t in EMPLOYEE_TOOLS)
    mcp_headers, _ = token_for(db, demo[1]["E02"])
    with TestClient(client.app) as running:
        session_headers = initialize(running, mcp_headers)
        tools_res = running.post(
            "/mcp",
            headers=session_headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert tools_res.status_code == 200
        assert "appeal_decision" not in {
            tool["name"] for tool in tools_res.json()["result"]["tools"]
        }
        result = call(running, session_headers, "appeal_decision", args)
        assert result.get("isError"), result
    legacy = _seed_legacy_appeal(
        db, owner, request.id, request.items[0].id, "历史合成申诉"
    )
    appeal_id = str(legacy.id)
    assert client.get(f"{base}/{appeal_id}", headers=headers).status_code == 200
    assert client.get(f"{base}/{appeal_id}", headers=other).status_code == 404
    assert (
        client.post(
            f"{base}/{appeal_id}/resolve",
            headers=headers,
            json={"status": "upheld", "reason": "无权处理"},
        ).status_code
        == 403
    )
    # The recorded acting-for user can read even without an employee identity.
    decision = db.exec(
        select(service.ReviewDecision).where(
            service.ReviewDecision.org_id == owner.org_id,
            service.ReviewDecision.request_id == request.id,
        )
    ).one()
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    decision.acting_for_user_id = admin.user_id
    db.commit()
    assert appeal.read_appeal(
        replace(admin, employee_id=None, is_org_admin=False), db, UUID(appeal_id)
    ).id
    assert before_passwords == {
        user.id: user.hashed_password for user in db.exec(select(User)).all()
    }


def test_create_appeal_disabled_even_with_existing_open_appeal(
    db: Session, demo: tuple
) -> None:
    owner, request = pending(db, demo)
    service.decide(
        manager(db, demo),
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.add(
        ReviewAppeal(
            org_id=owner.org_id,
            request_id=request.id,
            item_id=request.items[0].id,
            employee_id=owner.employee_id,
            reason="已存在的合成申诉",
        )
    )
    db.commit()
    with pytest.raises(HTTPException) as disabled:
        appeal.appeal_decision(
            owner, db, request.id, request.items[0].id, "重复的合成申诉"
        )
    assert disabled.value.status_code == 410


def test_appeal_migration_roundtrip(migration_engine: Engine) -> None:
    migrate(migration_engine, "downgrade", "b141001bc001")
    with migration_engine.connect() as connection:
        assert "review_appeal" not in inspect(connection).get_table_names()
    migrate(migration_engine, "upgrade", "b127001bc001")
    with migration_engine.connect() as connection:
        inspector = inspect(connection)
        assert {
            tuple(fk["constrained_columns"])
            for fk in inspector.get_foreign_keys("review_appeal")
        } >= {
            ("org_id", "item_id"),
            ("org_id", "request_id"),
            ("org_id", "employee_id"),
            ("org_id", "resolved_by_user_id"),
        }
        assert (
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == "b127001bc001"
        )
        assert next(
            i
            for i in inspector.get_indexes("review_appeal")
            if i["name"] == "uq_open_appeal_item"
        )["unique"]


def test_list_my_appeals_isolation_ordering_and_routes_nere3003(
    db: Session, demo: tuple, client: TestClient
) -> None:
    """NERE-3003 SF-1..SF-4: /appeals/mine isolation, ordering, routing and self-lock."""
    from datetime import UTC, datetime

    from app.domains.org.models import OrgMembership
    from app.domains.review.models import AppealStatus

    owner, request = pending(db, demo)
    reviewer = manager(db, demo)
    service.decide(
        reviewer,
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.commit()
    other_owner = actor(db, owner.org_id, "employee.algorithm@demo.example.com")
    other_emp_id = other_owner.employee_id
    assert other_emp_id is not None and other_emp_id != owner.employee_id
    _, other_req = pending(
        db,
        demo,
        principal=other_owner,
        items=[
            {
                "op": "add",
                "capability_key": "backend_api",
                "level": "routine",
                "statement": "他人合成判断",
            }
        ],
    )
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    service.decide(
        admin,
        db,
        other_req.id,
        other_req.revision,
        values(other_req, ItemDecision.REJECTED),
    )
    db.commit()

    now = datetime.now(UTC)

    def mk(
        req: object, emp_id: UUID, reason: str, status: AppealStatus, **kw: object
    ) -> ReviewAppeal:
        r = ReviewAppeal(
            org_id=owner.org_id,
            request_id=req.id,
            item_id=req.items[0].id,
            employee_id=emp_id,
            reason=reason,
            status=status,
            **kw,
        )  # type: ignore[attr-defined,arg-type]
        db.add(r)
        return r

    own_upheld = mk(
        request,
        owner.employee_id,
        "已维持的历史申诉",
        AppealStatus.UPHELD,
        created_at=now - timedelta(days=3),
        resolved_at=now - timedelta(days=2),
        resolution_note="证据仍不足",
    )
    own_reopened = mk(
        request,
        owner.employee_id,
        "已支持的历史申诉",
        AppealStatus.REOPENED,
        created_at=now - timedelta(days=1),
        resolved_at=now - timedelta(hours=12),
        resolution_note="允许补充重提",
    )
    own_open = mk(
        request,
        owner.employee_id,
        "进行中的本人申诉",
        AppealStatus.OPEN,
        created_at=now - timedelta(days=2),
    )
    foreign_emp_appeal = mk(
        other_req, other_emp_id, "他人进行中的申诉", AppealStatus.OPEN, created_at=now
    )
    db.commit()

    base, emp_headers = f"/api/v1/orgs/{owner.org_id}/appeals", demo[2]["employee"]
    res = client.get(f"{base}/mine", headers=emp_headers)
    assert res.status_code == 200
    payload = res.json()
    assert [row["id"] for row in payload] == [
        str(own_open.id),
        str(own_reopened.id),
        str(own_upheld.id),
    ]
    assert payload[0]["capability_name"] and payload[0]["reason"] == "进行中的本人申诉"
    assert (
        payload[1]["resolution_note"] == "允许补充重提"
        and payload[1]["resolved_at"] is not None
    )
    assert str(foreign_emp_appeal.id) not in {row["id"] for row in payload}
    assert client.get(f"{base}/{own_open.id}", headers=emp_headers).status_code == 200
    assert client.get(
        f"/api/v1/orgs/{uuid4()}/appeals/mine", headers=emp_headers
    ).status_code in (403, 404)
    assert appeal.list_my_appeals(replace(owner, employee_id=None), db) == []
    # SF-1 (manager HTTP): sees only own appeal, never subordinate's open appeal.
    mgr_appeal = ReviewAppeal(
        org_id=owner.org_id,
        request_id=request.id,
        item_id=request.items[0].id,
        employee_id=reviewer.employee_id,
        reason="经理本人申诉",
        status=AppealStatus.UPHELD,
    )
    db.add(mgr_appeal)
    db.commit()
    mgr_res = client.get(f"{base}/mine", headers=demo[2]["manager"])
    assert mgr_res.status_code == 200
    assert [row["id"] for row in mgr_res.json()] == [str(mgr_appeal.id)]
    assert client.get(base, headers=emp_headers).status_code == 403

    admin_membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == owner.org_id, OrgMembership.user_id == admin.user_id
        )
    ).one()
    # SF-2 (HTTP): unlinked account with employee_id=None gets 200 [].
    orig_emp_id, admin_membership.employee_id = admin_membership.employee_id, None
    db.add(admin_membership)
    db.commit()
    unlinked_res = client.get(f"{base}/mine", headers=demo[2]["admin"])
    assert unlinked_res.status_code == 200 and unlinked_res.json() == []
    admin_membership.employee_id = orig_emp_id
    db.add(admin_membership)
    db.commit()
    foreign_emp_appeal.status = AppealStatus.UPHELD
    db.add(foreign_emp_appeal)
    db.flush()
    admin_emp_id = demo[1]["E12"].id
    admin_appeal = ReviewAppeal(
        org_id=owner.org_id,
        request_id=other_req.id,
        item_id=other_req.items[0].id,
        employee_id=admin_emp_id,
        reason="管理员本人申诉",
        status=AppealStatus.OPEN,
    )
    db.add(admin_appeal)
    prev_emp_id, admin_membership.employee_id = (
        admin_membership.employee_id,
        admin_emp_id,
    )
    db.add(admin_membership)
    db.commit()
    try:
        self_resolve = client.post(
            f"{base}/{admin_appeal.id}/resolve",
            headers=demo[2]["admin"],
            json={"status": "upheld", "reason": "尝试自审"},
        )
        assert self_resolve.status_code == 403
        assert self_resolve.headers.get("X-Error-Code") == "self_approval_forbidden"
        db.refresh(admin_appeal)
        assert admin_appeal.status == AppealStatus.OPEN
    finally:
        admin_membership.employee_id = prev_emp_id
        db.add(admin_membership)
        db.commit()


def test_profile_disputed_count_includes_retired_unclaimed_capability_nere3003(
    db: Session, demo: tuple
) -> None:
    """NERE-3003 SF-5: retired capability with open appeal and no claim counts as disputed."""
    from app.domains.capability.models import (
        CapabilityDefinition,
        CapabilitySchemaVersion,
        SchemaStatus,
    )
    from app.domains.profile.service import read_profile
    from app.domains.review.models import AppealStatus

    owner, request = pending(db, demo)
    service.decide(
        manager(db, demo),
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.commit()
    retired_schema = CapabilitySchemaVersion(
        org_id=owner.org_id, version=999, status=SchemaStatus.RETIRED
    )
    db.add(retired_schema)
    db.flush()
    retired_cap = CapabilityDefinition(
        org_id=owner.org_id,
        schema_version_id=retired_schema.id,
        key="retired_unclaimed_cap",
        name="已下线能力",
    )
    db.add(retired_cap)
    # Newer retired version with same key must NOT override the appealed definition.
    newer_schema = CapabilitySchemaVersion(
        org_id=owner.org_id, version=1000, status=SchemaStatus.RETIRED
    )
    db.add(newer_schema)
    db.flush()
    db.add(
        CapabilityDefinition(
            org_id=owner.org_id,
            schema_version_id=newer_schema.id,
            key="retired_unclaimed_cap",
            name="已改名新版本",
        )
    )
    db.flush()
    changed = db.get(ChangeItem, request.items[0].id)
    assert changed is not None
    changed.capability_definition_id = retired_cap.id
    db.add(changed)
    appeal_row = _seed_legacy_appeal(
        db, owner, request.id, request.items[0].id, "下线能力申诉"
    )
    view = read_profile(db, owner, owner.employee_id)
    hit = next(i for i in view.items if i.capability.key == "retired_unclaimed_cap")
    assert (
        view.counts.disputed >= 1
        and hit.status == "disputed"
        and hit.retired is True
        and hit.capability.id == retired_cap.id
        and hit.capability.name == "已下线能力"
    )
    appeal_row.status = AppealStatus.UPHELD
    db.add(appeal_row)
    db.commit()
    after = read_profile(db, owner, owner.employee_id)
    assert after.counts.disputed == 0
    assert not any(i.capability.key == "retired_unclaimed_cap" for i in after.items)
