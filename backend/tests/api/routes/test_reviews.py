import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import delete, event, func, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.domains.audit.models import AuditEvent
from app.domains.base import utc_now
from app.domains.capability.schemas import DictionaryDefinition
from app.domains.capability.service import get_schema, list_capabilities, save_version
from app.domains.change_request import employee
from app.domains.change_request.models import (
    ChangeItem,
    ChangeItemEvidence,
    ChangeOp,
    ItemDecision,
    ProfileChangeRequest,
    RequestOrigin,
    RequestStatus,
    ReviewDecision,
    ReviewVia,
    SubmissionVia,
)
from app.domains.change_request.schemas import ItemInput
from app.domains.change_request.service import review_statuses
from app.domains.evidence.models import Evidence, EvidenceKind, Visibility
from app.domains.evidence.service import append_evidence, read_evidence
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org.models import (
    Department,
    Employee,
    OrgMembership,
    ReportingLine,
    Role,
    RoleGrant,
)
from app.domains.profile.models import (
    ClaimEvidence,
    EvidenceRelation,
    ProfileClaim,
    ProfileVersion,
)
from app.domains.review import service
from app.domains.review.models import ReviewAppeal
from app.domains.review.publish import current_claims, publish
from app.domains.review.routing import can_review, review_assignment, reviewers_for
from app.domains.review.schemas import (
    BatchApproveInput,
    DecisionInput,
    PendingReviews,
    ReviewSummary,
)
from app.domains.work.models import Task, WorkEvent
from app.models import User


def actor(db: Session, org_id: UUID, email: str) -> Principal:
    user = db.exec(select(User).where(User.email == email)).one()
    return get_org_principal(org_id, user, db)


def pending(
    db: Session,
    demo: tuple,
    *,
    items: list[dict] | None = None,
    role: str = "employee.platform",
    principal: Principal | None = None,
) -> tuple[Principal, employee.ChangeRequestPublic]:
    subject = demo[1]["E02" if role == "employee.platform" else "E01"]
    principal = principal or actor(db, subject.org_id, f"{role}@demo.example.com")
    draft = employee.save_draft(
        principal,
        db,
        None,
        [
            ItemInput.model_validate(i)
            for i in (
                items
                or [
                    {
                        "op": "modify",
                        "capability_key": "backend_api",
                        "statement": "合成的更新判断",
                        "owner_statement": "员工确认的合成依据",
                        "level": "routine",
                    }
                ]
            )
        ],
        "web",
    )
    result = employee.submit(principal, db, draft.id, draft.revision, "web")
    db.commit()
    return principal, result


def values(
    request: employee.ChangeRequestPublic,
    decision: ItemDecision = ItemDecision.APPROVED,
) -> list[DecisionInput]:
    return [
        DecisionInput(item_id=i.id, decision=decision, reason="合成审批原因")
        for i in request.items
    ]


def manager(db: Session, demo: tuple) -> Principal:
    return actor(db, demo[1]["E01"].org_id, "manager.platform@demo.example.com")


def add_manager(db: Session, subject: Employee, department_id: UUID) -> OrgMembership:
    user = User(
        username=str(uuid4()), email=f"{uuid4()}@example.com", hashed_password="unused"
    )
    db.add(user)
    db.flush()
    member = OrgMembership(
        org_id=subject.org_id, user_id=user.id, employee_id=subject.id
    )
    db.add(member)
    db.flush()
    db.add(
        RoleGrant(
            org_id=subject.org_id,
            membership_id=member.id,
            role=Role.DEPT_MANAGER,
            department_id=department_id,
        )
    )
    db.commit()
    return member


def test_http_approve_freezes_snapshot_and_replaces_claim(
    demo: tuple, client: TestClient, db: Session
) -> None:
    owner, request = pending(db, demo)
    url, _, auth = demo
    original = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    previous = db.exec(
        select(ProfileVersion)
        .where(
            ProfileVersion.org_id == owner.org_id,
            ProfileVersion.subject_employee_id == owner.employee_id,
        )
        .order_by(ProfileVersion.revision.desc())
    ).first()
    listed = client.get(f"{url}/reviews", headers=auth["manager"])
    assert listed.status_code == 200
    summary = next(r for r in listed.json()["data"] if r["id"] == str(request.id))
    assert (
        summary["owner_reviewed"]
        and summary["can_decide"]
        and summary["item_count"] == 1
    )
    detail = client.get(f"{url}/reviews/{request.id}", headers=auth["manager"]).json()
    assert detail["items"][0]["before"]["id"] == str(original.id)
    assert detail["items"][0]["after"]["owner_statement"] == "员工确认的合成依据"
    assert any(e["content"] for e in detail["items"][0]["evidence"])
    result = client.post(
        f"{url}/reviews/{request.id}/decisions",
        headers=auth["manager"],
        json={
            "revision": request.revision,
            "decisions": [d.model_dump(mode="json") for d in values(request)],
            "comment": "整体合成意见",
        },
    )
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["status"] == "approved" and data["returned_request_id"] is None
    db.expire_all()
    claim = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    assert claim.id != original.id and claim.supersedes_claim_id == original.id
    assert (
        claim.assessment_status == "confirmed" and claim.statement == "合成的更新判断"
    )
    version = db.get(ProfileVersion, UUID(data["published_version_id"]))
    assert (
        version.revision == previous.revision + 1
        and version.supersedes_version_id == previous.id
    )
    assert version.published_by == {**claim.generated_by}
    assert version.published_by["via"] == "web"
    assert version.published_by["request_id"] == str(request.id)
    frozen = next(c for c in version.snapshot["claims"] if c["id"] == str(claim.id))
    assert frozen["evidence"] and all(
        set(e) == {"id", "kind", "title", "relation"} for e in frozen["evidence"]
    )
    item = db.get(ChangeItem, request.items[0].id)
    assert item.published_claim_id == claim.id and item.decision == "approved"
    notes = db.exec(
        select(Evidence).where(
            Evidence.org_id == owner.org_id, Evidence.source_ref == data["decision_id"]
        )
    ).one()
    assert (
        notes.kind == EvidenceKind.MANAGER_REVIEW
        and notes.visibility == Visibility.RESTRICTED
    )
    assert read_evidence(db, owner, notes.id).content["comment"] == "整体合成意见"
    assert db.get(ProfileChangeRequest, request.id).decided_at is not None
    inbox = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == owner.org_id, InboxItem.request_id == request.id
        )
    ).all()
    assert any(i.kind == InboxKind.REVIEW_REQUESTED and i.done_at for i in inbox)
    assert any(
        i.kind == InboxKind.DECIDED and i.recipient_employee_id == owner.employee_id
        for i in inbox
    )


@pytest.mark.parametrize("mode", ["mixed", "rejected"])
def test_mixed_and_all_return_or_reject(demo: tuple, db: Session, mode: str) -> None:
    owner, request = pending(
        db,
        demo,
        items=[
            {
                "op": "add",
                "capability_key": key,
                "statement": "合成能力",
                "owner_statement": f"合成依据 {key}",
                "uncertainty": "合成不确定说明",
            }
            for key in ("automated_testing", "observability", "technical_docs")
        ],
    )
    decisions = values(request, ItemDecision.REJECTED)
    if mode == "mixed":
        decisions[0].decision = ItemDecision.APPROVED
    result = service.decide(
        manager(db, demo), db, request.id, request.revision, decisions
    )
    db.commit()
    assert result.status == ("approved" if mode == "mixed" else "rejected")
    assert bool(result.published_version_id) == (mode == "mixed")
    draft = employee.my_requests(owner, db, "all")
    child = next(r for r in draft.data if r.id == result.returned_request_id)
    assert child.parent_request_id == request.id and child.status == "draft"
    assert len(child.items) == (2 if mode == "mixed" else 3)
    assert all(
        i.decision is None and i.decision_reason == "合成审批原因" and i.uncertainty
        for i in child.items
    )
    for item in child.items:
        original = next(
            i for i in request.items if i.capability.key == item.capability.key
        )
        assert {e.evidence_id for e in item.evidence} == {
            e.evidence_id for e in original.evidence
        }
    notes = db.exec(
        select(Evidence).where(
            Evidence.org_id == owner.org_id,
            Evidence.source_ref == str(result.decision_id),
        )
    ).one()
    assert len(notes.content["reasons"]) == 3


def test_admin_without_employee_is_fallback_and_access_expires(
    demo: tuple, db: Session, client: TestClient
) -> None:
    owner, request = pending(db, demo, role="manager.platform")
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    assert admin.employee_id is None
    reviewer = reviewers_for(db, owner.org_id, owner.employee_id)
    assert admin.user_id in reviewer
    detail = service.get_review(admin, db, request.id)
    evidence_id = detail.items[0].evidence[-1].id
    assert detail.items[0].evidence[-1].content is not None
    assert read_evidence(db, admin, evidence_id).content is not None
    url, _, auth = demo
    inbox = client.get(f"{url}/me/inbox", headers=auth["admin"])
    assert inbox.status_code == 200
    assert all(
        db.get(InboxItem, UUID(i["id"])).recipient_user_id == admin.user_id
        for i in inbox.json()["data"]
    )
    notification = next(
        i for i in inbox.json()["data"] if i["request_id"] == str(request.id)
    )
    assert (
        notification["kind"] == "review_requested"
        and inbox.json()["pending_count"] >= 1
    )
    assert (
        client.post(
            f"{url}/me/inbox/{notification['id']}/read", headers=auth["admin"]
        ).status_code
        == 200
    )
    foreign_notification = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == owner.org_id,
            InboxItem.recipient_employee_id == demo[1]["E02"].id,
        )
    ).first()
    assert foreign_notification is not None
    assert (
        client.post(
            f"{url}/me/inbox/{foreign_notification.id}/read", headers=auth["admin"]
        ).status_code
        == 404
    )
    response = client.post(
        f"{url}/reviews/{request.id}/decisions",
        headers=auth["admin"],
        json={
            "revision": request.revision,
            "decisions": [d.model_dump(mode="json") for d in values(request)],
        },
    )
    assert response.status_code == 200, response.text
    db.expire_all()
    decision = db.get(ReviewDecision, UUID(response.json()["decision_id"]))
    assert decision.reviewer_user_id == admin.user_id
    db.expire_all()
    assert db.get(InboxItem, UUID(notification["id"])).done_at is not None
    assert read_evidence(db, admin, evidence_id).content is None
    assert read_evidence(db, owner, evidence_id).content is not None
    history_url = f"{url}/employees/{owner.employee_id}/change-requests?status=all"
    admin_history = client.get(history_url, headers=auth["admin"]).json()["data"]
    owner_history = client.get(history_url, headers=auth["manager"]).json()["data"]
    assert (
        next(r for r in admin_history if r["id"] == str(request.id))["items"][0][
            "decision_reason"
        ]
        is None
    )
    assert (
        next(r for r in owner_history if r["id"] == str(request.id))["items"][0][
            "decision_reason"
        ]
        == "合成审批原因"
    )
    assert (
        client.get(f"{url}/reviews/{request.id}", headers=auth["admin"]).status_code
        == 403
    )


def test_routing_hierarchy_and_reporting_line_priority(
    demo: tuple, db: Session
) -> None:
    employees = demo[1]
    subject, direct, upper = employees["E02"], employees["E01"], employees["E04"]
    root = Department(org_id=subject.org_id, name="合成上级部门")
    db.add(root)
    db.flush()
    department = db.get(Department, subject.department_id)
    department.parent_department_id = root.id
    child = Department(
        org_id=subject.org_id, name="合成下级部门", parent_department_id=department.id
    )
    db.add(child)
    db.flush()
    subject.department_id = child.id
    upper_member = add_manager(db, upper, root.id)
    assert reviewers_for(db, subject.org_id, subject.id) == [manager(db, demo).user_id]
    assert reviewers_for(db, subject.org_id, direct.id) == [upper_member.user_id]
    db.add(
        ReportingLine(
            org_id=subject.org_id, employee_id=subject.id, manager_employee_id=upper.id
        )
    )
    db.commit()
    assert reviewers_for(db, subject.org_id, subject.id) == [upper_member.user_id]
    db.exec(
        delete(RoleGrant).where(
            RoleGrant.org_id == subject.org_id,
            RoleGrant.membership_id == upper_member.id,
        )
    )
    db.commit()
    assert reviewers_for(db, subject.org_id, subject.id) == [manager(db, demo).user_id]


@pytest.mark.parametrize("admin", [False, True])
def test_self_review_always_forbidden(
    demo: tuple, db: Session, client: TestClient, admin: bool
) -> None:
    owner, request = pending(db, demo, role="manager.platform")
    if admin:
        member = db.exec(
            select(OrgMembership).where(
                OrgMembership.org_id == owner.org_id,
                OrgMembership.user_id == owner.user_id,
            )
        ).one()
        db.add(
            RoleGrant(org_id=owner.org_id, membership_id=member.id, role=Role.ORG_ADMIN)
        )
        db.commit()
    url, _, auth = demo
    response = client.post(
        f"{url}/reviews/{request.id}/decisions",
        headers=auth["manager"],
        json={
            "revision": request.revision,
            "decisions": [d.model_dump(mode="json") for d in values(request)],
        },
    )
    assert response.status_code == 403


def test_missing_reviewer_visible_to_admin(demo: tuple, db: Session) -> None:
    owner, request = pending(db, demo, role="manager.platform")
    db.exec(
        delete(RoleGrant).where(
            RoleGrant.org_id == owner.org_id, RoleGrant.role == Role.ORG_ADMIN
        )
    )
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == owner.org_id, OrgMembership.user_id == owner.user_id
        )
    ).one()
    db.add(RoleGrant(org_id=owner.org_id, membership_id=member.id, role=Role.ORG_ADMIN))
    db.commit()
    principal = manager(db, demo)
    assert reviewers_for(db, owner.org_id, owner.employee_id) == []
    summary = next(
        r
        for r in service.list_pending_reviews(principal, db).data
        if r.id == request.id
    )
    assert not summary.can_decide and summary.unavailable_reason == "没有可用的审批人"
    assert (
        db.get(ProfileChangeRequest, request.id).status == RequestStatus.PENDING_REVIEW
    )


def test_nonreviewers_and_foreign_tenant_are_denied(
    demo: tuple, db: Session, client: TestClient
) -> None:
    _, request = pending(db, demo)
    url, employees, auth = demo
    add_manager(db, employees["E03"], employees["E04"].department_id)
    unrelated = actor(
        db,
        employees["E01"].org_id,
        db.get(
            User,
            db.exec(
                select(OrgMembership.user_id).where(
                    OrgMembership.org_id == employees["E01"].org_id,
                    OrgMembership.employee_id == employees["E03"].id,
                )
            ).one(),
        ).email,
    )
    with pytest.raises(HTTPException) as error:
        service.get_review(unrelated, db, request.id)
    assert error.value.status_code == 403
    for role in ("employee", "foreign", "admin"):
        expected = 404 if role == "foreign" else 403
        assert (
            client.get(f"{url}/reviews/{request.id}", headers=auth[role]).status_code
            == expected
        )
        assert (
            client.post(
                f"{url}/reviews/{request.id}/decisions",
                headers=auth[role],
                json={
                    "revision": request.revision,
                    "decisions": [d.model_dump(mode="json") for d in values(request)],
                },
            ).status_code
            == expected
        )
    assert service.list_pending_reviews(unrelated, db).count == 0


@pytest.mark.parametrize("bad", ["revision", "missing", "duplicate", "reason"])
def test_invalid_decisions_leave_request_untouched(
    demo: tuple, db: Session, client: TestClient, bad: str
) -> None:
    _, request = pending(db, demo)
    body = {
        "revision": request.revision,
        "decisions": [d.model_dump(mode="json") for d in values(request)],
    }
    if bad == "revision":
        body["revision"] -= 1
    elif bad == "missing":
        body["decisions"] = []
    elif bad == "duplicate":
        body["decisions"] *= 2
    else:
        body["decisions"][0].update(decision="rejected", reason="  ")
    response = client.post(
        f"{demo[0]}/reviews/{request.id}/decisions",
        headers=demo[2]["manager"],
        json=body,
    )
    assert response.status_code == (409 if bad == "revision" else 422)
    db.expire_all()
    assert db.get(ProfileChangeRequest, request.id).status == "pending_review"
    assert not db.exec(
        select(ReviewDecision).where(ReviewDecision.request_id == request.id)
    ).all()


def test_jira_only_and_retract_and_attach(demo: tuple, db: Session) -> None:
    subject = demo[1]["E02"]
    evidence, _ = append_evidence(
        db,
        org_id=subject.org_id,
        subject_employee_id=subject.id,
        kind=EvidenceKind.WORK_RECORD,
        source="jira",
        source_ref="synthetic-review",
        title="合成 Jira 依据",
        content={"synthetic": True},
        visibility=Visibility.RESTRICTED,
        provenance={},
    )
    owner, request = pending(
        db,
        demo,
        items=[
            {
                "op": "add",
                "capability_key": "automated_testing",
                "statement": "仅 Jira 支持",
                "evidence_ids": [evidence.id],
            }
        ],
    )
    reviewer = manager(db, demo)
    assert service.get_review(reviewer, db, request.id).items[0].jira_only
    service.decide(reviewer, db, request.id, request.revision, values(request))
    db.commit()
    assert (
        current_claims(db, owner.org_id, owner.employee_id)[
            "automated_testing"
        ].assessment_status
        == "tentative"
    )
    original = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    links = db.exec(
        select(ClaimEvidence).where(
            ClaimEvidence.org_id == owner.org_id, ClaimEvidence.claim_id == original.id
        )
    ).all()
    _, attach = pending(
        db,
        demo,
        items=[
            {
                "op": "attach_evidence",
                "capability_key": "backend_api",
                "statement": "补依据",
                "evidence_ids": [evidence.id],
            }
        ],
    )
    attach_item = db.get(ChangeItem, attach.items[0].id)
    attach_item.explanation = "经理过目后的补充解释"
    db.add(attach_item)
    db.flush()
    row = next(
        r for r in service.list_pending_reviews(reviewer, db).data if r.id == attach.id
    )
    level = original.level or "—"
    assert row.capability_preview[0].endswith(f"{level} → {level}（仅补充依据）")
    service.decide(reviewer, db, attach.id, attach.revision, values(attach))
    db.commit()
    claim = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    assert claim.statement == original.statement and claim.level == original.level
    assert claim.assessment_status == original.assessment_status
    assert claim.explanation == attach_item.explanation != original.explanation
    assert set(
        db.exec(
            select(ClaimEvidence.evidence_id).where(ClaimEvidence.claim_id == claim.id)
        ).all()
    ) == {e.evidence_id for e in links} | {evidence.id}
    _, retract = pending(
        db,
        demo,
        items=[{"op": "retract", "capability_key": "backend_api", "statement": "撤销"}],
    )
    service.decide(reviewer, db, retract.id, retract.revision, values(retract))
    db.commit()
    removed = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    assert removed.assessment_status == "unknown" and removed.level is None
    assert not db.exec(
        select(ClaimEvidence).where(ClaimEvidence.claim_id == removed.id)
    ).all()


@pytest.mark.parametrize("change", ["removed_key", "level", "superseded"])
def test_obsolete_item_cannot_be_approved(
    demo: tuple, db: Session, change: str
) -> None:
    owner, request = pending(db, demo)
    reviewer = manager(db, demo)
    if change == "superseded":
        _, other = pending(db, demo)
        service.decide(reviewer, db, other.id, other.revision, values(other))
    else:
        schema = get_schema(db, owner.org_id)
        definitions = [
            DictionaryDefinition.model_validate(
                c.model_dump(
                    include={"key", "name", "category", "description", "level_rubric"}
                )
            )
            for c in list_capabilities(db, owner.org_id, schema.id)
        ]
        if change == "removed_key":
            definitions = [d for d in definitions if d.key != "backend_api"]
        else:
            for level in next(
                d for d in definitions if d.key == "backend_api"
            ).level_rubric.levels:
                level.key = f"changed_{level.key}"
        save_version(db, actor(db, owner.org_id, "admin@demo.example.com"), definitions)
    db.commit()
    detail = service.get_review(reviewer, db, request.id)
    assert not detail.items[0].approvable and detail.items[0].approval_blocked_reason
    with pytest.raises(HTTPException) as error:
        service.decide(reviewer, db, request.id, request.revision, values(request))
    assert error.value.status_code == 422
    db.rollback()
    result = service.decide(
        reviewer,
        db,
        request.id,
        request.revision,
        values(request, ItemDecision.REJECTED),
    )
    db.commit()
    assert result.status == "rejected"


def test_concurrent_reviewers_only_one_decides(demo: tuple, db: Session) -> None:
    owner, request = pending(db, demo)
    member = add_manager(db, demo[1]["E03"], demo[1]["E02"].department_id)
    second = get_org_principal(owner.org_id, db.get(User, member.user_id), db)
    principals = [manager(db, demo), second]
    barrier = Barrier(2)
    db.commit()

    def run(principal: Principal) -> int:
        with Session(engine) as session:
            barrier.wait(timeout=15)
            try:
                service.decide(
                    principal, session, request.id, request.revision, values(request)
                )
                session.commit()
                return 200
            except HTTPException as exc:
                session.rollback()
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, principals)) == [200, 409]
    assert (
        len(
            db.exec(
                select(ReviewDecision).where(ReviewDecision.request_id == request.id)
            ).all()
        )
        == 1
    )


def test_publish_and_decision_rollback_together(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, request = pending(db, demo)
    before = current_claims(db, owner.org_id, owner.employee_id)["backend_api"].id
    original = service.record_audit

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic transaction failure")

    monkeypatch.setattr(service, "record_audit", fail)
    with pytest.raises(RuntimeError, match="synthetic"):
        service.decide(
            manager(db, demo), db, request.id, request.revision, values(request)
        )
    db.rollback()
    assert db.get(ProfileChangeRequest, request.id).status == "pending_review"
    assert (
        current_claims(db, owner.org_id, owner.employee_id)["backend_api"].id == before
    )
    assert not db.exec(
        select(ReviewDecision).where(ReviewDecision.request_id == request.id)
    ).all()
    monkeypatch.setattr(service, "record_audit", original)
    service.decide(
        manager(db, demo),
        db,
        request.id,
        request.revision,
        values(request),
        via=ReviewVia.MCP,
        client_name="Synthetic MCP",
    )
    db.commit()


def test_publish_maps_current_dictionary_and_clears_old_dispute(
    demo: tuple, db: Session
) -> None:
    subject = demo[1]["E02"]
    old = current_claims(db, subject.org_id, subject.id)["backend_api"]
    old.assessment_status = "disputed"
    for existing in db.exec(
        select(ProfileChangeRequest).where(
            ProfileChangeRequest.org_id == subject.org_id,
            ProfileChangeRequest.subject_employee_id == subject.id,
        )
    ).all():
        existing.status = RequestStatus.WITHDRAWN
    db.commit()
    assert (
        review_statuses(db, subject.org_id, [subject.id], {subject.id})[subject.id]
        == "disputed"
    )
    owner, request = pending(db, demo)
    schema = get_schema(db, owner.org_id)
    definitions = [
        DictionaryDefinition.model_validate(
            c.model_dump(
                include={"key", "name", "category", "description", "level_rubric"}
            )
        )
        for c in list_capabilities(db, owner.org_id, schema.id)
    ]
    active = save_version(
        db, actor(db, owner.org_id, "admin@demo.example.com"), definitions
    )
    db.commit()
    result = service.decide(
        manager(db, demo), db, request.id, request.revision, values(request)
    )
    db.commit()
    new = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    assert new.capability_definition_id != old.capability_definition_id
    assert (
        db.get(ProfileVersion, result.published_version_id).schema_version_id
        == active.id
    )
    assert (
        review_statuses(db, owner.org_id, [owner.employee_id], {owner.employee_id})[
            owner.employee_id
        ]
        == "published"
    )


def test_dictionary_cannot_change_between_validation_and_publication(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, request = pending(db, demo)
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    schema = get_schema(db, owner.org_id)
    definitions = [
        DictionaryDefinition.model_validate(
            c.model_dump(
                include={"key", "name", "category", "description", "level_rubric"}
            )
        )
        for c in list_capabilities(db, owner.org_id, schema.id)
    ]
    original_publish = service.publish

    def publish_while_dictionary_changes(
        session: Session,
        row: ProfileChangeRequest,
        items: list[ChangeItem],
        decision: ReviewDecision,
    ) -> ProfileVersion:
        with Session(engine) as concurrent:
            concurrent.execute(text("SET LOCAL lock_timeout = '100ms'"))
            with pytest.raises(OperationalError) as error:
                save_version(concurrent, admin, definitions)
            assert error.value.orig.sqlstate == "55P03"
            concurrent.rollback()
        return original_publish(session, row, items, decision)

    monkeypatch.setattr(service, "publish", publish_while_dictionary_changes)
    service.decide(manager(db, demo), db, request.id, request.revision, values(request))
    db.commit()
    save_version(db, admin, definitions)
    db.commit()


@pytest.mark.parametrize("state", ["disabled", "inactive", "no_employee"])
def test_review_candidates_require_active_account_and_employment(
    demo: tuple, db: Session, state: str
) -> None:
    subject = demo[1]["E02"]
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == subject.org_id,
            OrgMembership.employee_id == demo[1]["E01"].id,
        )
    ).one()
    isolated_user = User(
        username=str(uuid4()), email=f"{uuid4()}@example.com", hashed_password="unused"
    )
    db.add(isolated_user)
    db.flush()
    member.user_id = isolated_user.id
    user_id = isolated_user.id
    if state == "disabled":
        db.get(User, user_id).is_active = False
    elif state == "inactive":
        demo[1]["E01"].employment_status = "inactive"
    else:
        member.employee_id = None
    db.commit()
    reviewers = reviewers_for(db, subject.org_id, subject.id)
    assert reviewers == sorted(set(reviewers))
    if state != "no_employee":
        assert user_id not in reviewers
        assert actor(db, subject.org_id, "admin@demo.example.com").user_id in reviewers
    else:
        assert reviewers == [user_id]
        _, request = pending(db, demo)
        principal = get_org_principal(subject.org_id, isolated_user, db)
        assert principal.employee_id is None
        detail = service.get_review(principal, db, request.id)
        assert detail.items
        from app.domains.inbox.service import my_inbox

        notifications = my_inbox(principal, db)
        assert any(i.request_id == request.id for i in notifications.data)
        result = service.decide(
            principal, db, request.id, request.revision, values(request)
        )
        db.commit()
        assert db.get(ReviewDecision, result.decision_id).reviewer_user_id == user_id


@pytest.mark.parametrize("original_source", ["self_report", "jira"])
def test_attach_preview_matches_published_jira_status(
    demo: tuple, db: Session, original_source: str
) -> None:
    subject = demo[1]["E02"]
    evidence_ids = []
    for index, source in enumerate([original_source, "jira"]):
        evidence, _ = append_evidence(
            db,
            org_id=subject.org_id,
            subject_employee_id=subject.id,
            kind=EvidenceKind.WORK_RECORD,
            source=source,
            source_ref=f"synthetic-attach-{index}",
            title="合成依据",
            content={"synthetic": True},
            visibility=Visibility.RESTRICTED,
            provenance={},
        )
        evidence_ids.append(evidence.id)
    owner, initial = pending(
        db,
        demo,
        items=[
            {
                "op": "add",
                "capability_key": "automated_testing",
                "statement": "合成判断",
                "evidence_ids": evidence_ids[:1],
            }
        ],
    )
    reviewer = manager(db, demo)
    service.decide(reviewer, db, initial.id, initial.revision, values(initial))
    db.commit()
    _, attach = pending(
        db,
        demo,
        items=[
            {
                "op": "attach_evidence",
                "capability_key": "automated_testing",
                "statement": "合成补充",
                "evidence_ids": evidence_ids[1:],
            }
        ],
    )
    detail = service.get_review(reviewer, db, attach.id)
    assert detail.items[0].jira_only == (original_source == "jira")
    service.decide(reviewer, db, attach.id, attach.revision, values(attach))
    db.commit()
    claim = current_claims(db, owner.org_id, owner.employee_id)["automated_testing"]
    assert claim.assessment_status == (
        "tentative" if original_source == "jira" else "confirmed"
    )
    assert set(
        db.exec(
            select(ClaimEvidence.evidence_id).where(
                ClaimEvidence.org_id == owner.org_id,
                ClaimEvidence.claim_id == claim.id,
            )
        ).all()
    ) == set(evidence_ids)


@pytest.mark.slow
def test_review_evidence_queries_are_batched(demo: tuple, db: Session) -> None:
    subject = demo[1]["E01"]
    reviewer = actor(db, subject.org_id, "admin@demo.example.com")
    requests = []
    for count in (1, 10):
        ids = []
        for index in range(count):
            key = f"synthetic-batch-{count}-{index}"
            task = Task(
                org_id=subject.org_id, source="jira", external_key=key, title=key
            )
            db.add(task)
            db.flush()
            work_event = WorkEvent(
                org_id=subject.org_id,
                actor_employee_id=subject.id,
                task_id=task.id,
                source="jira",
                source_ref=key,
                action="合成工作记录",
                occurred_at=utc_now(),
            )
            db.add(work_event)
            db.flush()
            evidence, _ = append_evidence(
                db,
                org_id=subject.org_id,
                subject_employee_id=subject.id,
                kind=EvidenceKind.WORK_RECORD,
                source="jira",
                source_ref=key,
                title=key,
                content={"synthetic": True},
                visibility=Visibility.RESTRICTED,
                provenance={},
                event_id=work_event.id,
            )
            ids.append(evidence.id)
            pending(
                db,
                demo,
                role="manager.platform",
                items=[
                    {
                        "op": "modify",
                        "capability_key": "backend_api",
                        "statement": "合成的其他待审批请求",
                        "evidence_ids": [evidence.id],
                    }
                ],
            )
        _, request = pending(
            db,
            demo,
            role="manager.platform",
            items=[
                {
                    "op": "modify",
                    "capability_key": "backend_api",
                    "statement": "合成判断",
                    "evidence_ids": ids,
                }
            ],
        )
        requests.append(request)
    counts = []
    queries = []

    def record(*args: object) -> None:
        queries.append(args[2])

    for request in requests:
        queries.clear()

        db.expire_all()
        event.listen(engine, "before_cursor_execute", record)
        try:
            detail = service.get_review(reviewer, db, request.id)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        counts.append(len(queries))
        assert len(detail.items[0].evidence) == len(request.items[0].evidence)
        for evidence in detail.items[0].evidence:
            assert evidence.content == {"synthetic": True}
            assert evidence.work_event is not None and evidence.task is not None
            assert evidence.task.external_key == evidence.source_ref
            assert not evidence.redacted
        assert detail.items[0].after.evidence == request.items[0].evidence
    assert abs(counts[1] - counts[0]) <= 1, counts


@pytest.mark.parametrize(
    "status",
    [RequestStatus.PENDING_REVIEW, RequestStatus.APPROVED, RequestStatus.WITHDRAWN],
)
@pytest.mark.parametrize("revision_delta", [0, -1, 1])
@pytest.mark.parametrize("role", ["admin", "employee"])
def test_decide_checks_authority_before_revision_and_status(
    demo: tuple,
    db: Session,
    client: TestClient,
    status: RequestStatus,
    revision_delta: int,
    role: str,
) -> None:
    _, request = pending(db, demo)
    row = db.get(ProfileChangeRequest, request.id)
    row.status = status
    db.commit()
    response = client.post(
        f"{demo[0]}/reviews/{request.id}/decisions",
        headers=demo[2][role],
        json={
            "revision": request.revision + revision_delta,
            "decisions": [d.model_dump(mode="json") for d in values(request)],
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "你不是当前审批人，或不能审批本人的请求"
        if role == "admin"
        else "不能审批本人的请求，请由汇报线上级处理"
    )


@pytest.mark.parametrize("op", [ChangeOp.ATTACH_EVIDENCE, ChangeOp.RETRACT])
def test_publish_missing_target_raises_conflict(
    demo: tuple, db: Session, op: ChangeOp
) -> None:
    owner, request = pending(db, demo)
    item = db.get(ChangeItem, request.items[0].id)
    definition = next(
        c
        for c in list_capabilities(db, owner.org_id, get_schema(db, owner.org_id).id)
        if c.key == "technical_docs"
    )
    assert "technical_docs" not in current_claims(db, owner.org_id, owner.employee_id)
    item.op, item.capability_definition_id, item.after = (
        op,
        definition.id,
        None,
    )
    decision = ReviewDecision(
        org_id=owner.org_id,
        request_id=request.id,
        reviewer_user_id=manager(db, demo).user_id,
        request_revision=request.revision,
        via=ReviewVia.WEB,
    )
    db.add(decision)
    db.flush()
    with pytest.raises(employee.RequestConflict, match="目标判断不存在"):
        publish(db, db.get(ProfileChangeRequest, request.id), [item], decision)
    db.rollback()


def test_review_batch_does_not_bypass_employee_scope(demo: tuple, db: Session) -> None:
    _, request = pending(db, demo)
    foreign_subject = demo[1]["E04"]
    evidence, _ = append_evidence(
        db,
        org_id=foreign_subject.org_id,
        subject_employee_id=foreign_subject.id,
        kind=EvidenceKind.WORK_RECORD,
        source="synthetic",
        source_ref="outside-scope",
        title="合成范围外证据",
        content={"synthetic": True},
        visibility=Visibility.RESTRICTED,
        provenance={},
    )
    db.add(
        ChangeItemEvidence(
            org_id=foreign_subject.org_id,
            item_id=request.items[0].id,
            evidence_id=evidence.id,
            relation=EvidenceRelation.SUPPORTS,
        )
    )
    db.commit()
    with pytest.raises(HTTPException) as error:
        service.get_review(manager(db, demo), db, request.id)
    assert error.value.status_code == 404


def test_request_timeline_tracks_decision_version_and_private_returned_draft(
    demo: tuple, client: TestClient, db: Session
) -> None:
    owner, request = pending(
        db,
        demo,
        items=[
            {
                "op": "modify",
                "capability_key": "backend_api",
                "statement": "合成批准项",
            },
            {
                "op": "add",
                "capability_key": "automated_testing",
                "statement": "合成退回项",
            },
        ],
    )
    url, employees, auth = demo
    result = service.decide(
        manager(db, demo),
        db,
        request.id,
        request.revision,
        [
            DecisionInput(item_id=request.items[0].id, decision=ItemDecision.APPROVED),
            DecisionInput(
                item_id=request.items[1].id,
                decision=ItemDecision.REJECTED,
                reason="请补充依据",
            ),
        ],
        via=ReviewVia.MCP,
        client_name="合成客户端",
    )
    db.commit()
    base = f"{url}/employees/{owner.employee_id}"
    timeline_url = f"{base}/change-requests/{request.id}/timeline"
    response = client.get(timeline_url, headers=auth["employee"])
    assert response.status_code == 200
    events = response.json()
    assert [e["at"] for e in events] == sorted(e["at"] for e in events)
    assert {e["action"] for e in events} == {
        "created",
        "submitted",
        "decided",
        "published",
        "returned",
    }
    decision = next(e for e in events if e["action"] == "decided")
    assert decision["via"] == "mcp" and decision["client_name"] == "合成客户端"
    assert decision["reviewer"] == db.get(User, manager(db, demo).user_id).full_name
    returned = next(e for e in events if e["action"] == "returned")
    assert returned["request_id"] == str(result.returned_request_id)
    manager_events = client.get(timeline_url, headers=auth["manager"]).json()
    assert not any(e["action"] == "returned" for e in manager_events)
    versions = client.get(f"{base}/profile-versions", headers=auth["employee"]).json()[
        "data"
    ]
    assert versions[0]["via"] == "mcp" and versions[0]["request_id"] == str(request.id)
    assert (
        next(e for e in events if e["action"] == "published")["version"]
        == versions[0]["revision"]
    )
    for denied in [
        timeline_url.replace(str(owner.employee_id), str(employees["E03"].id)),
        timeline_url.replace(str(request.id), str(uuid4())),
    ]:
        assert client.get(denied, headers=auth["employee"]).status_code == 404
    assert client.get(timeline_url, headers=auth["foreign"]).status_code == 404
    assert (
        client.get(
            f"{base}/change-requests/{result.returned_request_id}/timeline",
            headers=auth["manager"],
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"{base}/change-requests/{result.returned_request_id}/timeline",
            headers=auth["employee"],
        ).status_code
        == 200
    )


def test_request_timeline_withdrawal_and_admin_account_name(
    demo: tuple, client: TestClient, db: Session
) -> None:
    owner, request = pending(db, demo)
    employee.withdraw(owner, db, request.id)
    db.commit()
    url, _, auth = demo
    events = client.get(
        f"{url}/employees/{owner.employee_id}/change-requests/{request.id}/timeline",
        headers=auth["employee"],
    ).json()
    assert events[-1]["action"] == "withdrawn"
    owner, request = pending(db, demo, role="manager.platform")
    admin = actor(db, owner.org_id, "admin@demo.example.com")
    assert admin.employee_id is None
    service.decide(admin, db, request.id, request.revision, values(request))
    db.commit()
    events = client.get(
        f"{url}/employees/{owner.employee_id}/change-requests/{request.id}/timeline",
        headers=auth["admin"],
    ).json()
    assert (
        next(e for e in events if e["action"] == "decided")["reviewer"]
        == db.get(User, admin.user_id).full_name
    )


# Merged from test_m47_review_reason.py (NERE-581).
@pytest.mark.parametrize(
    "route", ["admin", "direct", "department", "parent", "delegate"]
)
def test_review_assignment_reason(
    demo: tuple, db: Session, client: TestClient, route: str
) -> None:
    url, employees, auth = demo
    subject = employees["E01" if route == "admin" else "E02"]
    if route == "direct":
        db.add(
            ReportingLine(
                org_id=subject.org_id,
                employee_id=subject.id,
                manager_employee_id=employees["E01"].id,
            )
        )
    if route == "parent":
        child = Department(
            org_id=subject.org_id,
            name="合成下级部门",
            parent_department_id=subject.department_id,
        )
        db.add(child)
        db.flush()
        subject.department_id = child.id
        db.add(subject)
    if route == "delegate":
        from tests.api.routes.test_review_delegations import setup_delegation

        setup_delegation(db, demo)
    db.commit()
    expected_emails = (
        ["admin@demo.example.com", settings.FIRST_SUPERUSER]
        if route == "admin"
        else ["manager.platform@demo.example.com"]
    )
    expected_reviewers = sorted(
        db.exec(select(User.id).where(User.email.in_(expected_emails))).all()
    )
    _, request = pending(
        db, demo, role="manager.platform" if route == "admin" else "employee.platform"
    )
    response = client.get(
        f"{url}/reviews/{request.id}",
        headers=auth["admin" if route in ("admin", "delegate") else "manager"],
    )
    assert response.status_code == 200, response.text
    department_name = db.exec(
        select(Department.name).where(
            Department.org_id == subject.org_id,
            Department.id == employees["E01"].department_id,
        )
    ).one()
    assert (
        response.json()["assignment_reason"]
        == {
            "admin": "申请人所在部门和上级部门都没有部门经理，由企业管理员审批",
            "direct": "申请人的直属上级，并且是该部门的部门经理",
            "department": "申请人所在部门的部门经理",
            "parent": f"申请人上级部门 {department_name} 的部门经理",
            "delegate": None,
        }[route]
    )
    if route == "delegate":
        assert response.json()["acting_for_name"]
    assert review_assignment(db, subject.org_id, subject.id)[0] == expected_reviewers
    assert reviewers_for(db, subject.org_id, subject.id) == expected_reviewers


def test_pending_inbox_matches_reference_with_constant_queries(
    demo: tuple, db: Session
) -> None:
    people = demo[1]
    mgr = manager(db, demo)
    org_id = mgr.org_id
    root = Department(org_id=org_id, name="Synthetic parent")
    db.add(root)
    db.flush()
    department = db.get_one(Department, people["E01"].department_id)
    department.parent_department_id = root.id
    upper = add_manager(db, people["E04"], root.id)
    people["E04"].department_id = root.id
    db.exec(
        delete(RoleGrant).where(
            RoleGrant.org_id == org_id, RoleGrant.role == Role.ORG_ADMIN
        )
    )
    db.add(RoleGrant(org_id=org_id, membership_id=upper.id, role=Role.ORG_ADMIN))
    db.commit()
    upper_p = get_org_principal(org_id, db.get_one(User, upper.user_id), db)
    owner = actor(db, org_id, "employee.platform@demo.example.com")
    capability = list_capabilities(db, org_id, get_schema(db, org_id).id)[0]
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    def reference(p: Principal) -> PendingReviews:
        data = []
        for request, subject, dept in db.exec(
            select(ProfileChangeRequest, Employee, Department)
            .join(
                Employee,
                (col(Employee.id) == ProfileChangeRequest.subject_employee_id)
                & (col(Employee.org_id) == ProfileChangeRequest.org_id),
            )
            .outerjoin(
                Department,
                (col(Department.id) == Employee.department_id)
                & (col(Department.org_id) == Employee.org_id),
            )
            .where(
                ProfileChangeRequest.org_id == org_id,
                ProfileChangeRequest.status == RequestStatus.PENDING_REVIEW,
            )
            .order_by(
                col(ProfileChangeRequest.submitted_at), col(ProfileChangeRequest.id)
            )
        ).all():
            reviewers = reviewers_for(db, org_id, subject.id)
            rep = can_review(db, p, subject.id)
            allowed = rep is not None
            if not allowed and not (p.is_org_admin and not reviewers):
                continue
            count = len(
                db.exec(
                    select(ChangeItem.id).where(
                        ChangeItem.org_id == org_id,
                        ChangeItem.request_id == request.id,
                        col(ChangeItem.decision).is_(None),
                    )
                ).all()
            )
            data.append(
                ReviewSummary(
                    id=request.id,
                    subject_employee_id=subject.id,
                    employee_name=subject.display_name,
                    department_name=dept.name if dept else None,
                    submitted_at=request.submitted_at,
                    submitted_via=request.submitted_via,
                    client_name=request.client_name,
                    owner_reviewed=request.submitted_via
                    != SubmissionVia.ADMIN_HANDOVER,
                    item_count=count,
                    can_decide=allowed,
                    unavailable_reason=None if reviewers else "没有可用的审批人",
                    revision=request.revision,
                )
            )
        return PendingReviews(data=data, count=len(data))

    def add_request(subject: Employee, index: int) -> UUID:
        request = ProfileChangeRequest(
            org_id=org_id,
            subject_employee_id=subject.id,
            origin=RequestOrigin.MANUAL,
            status=RequestStatus.PENDING_REVIEW,
            author={},
            submitted_via=SubmissionVia.ADMIN_HANDOVER
            if index % 2
            else SubmissionVia.WEB,
            submitted_at=utc_now(),
        )
        db.add(request)
        db.flush()
        for position in range(index % 3):
            db.add(
                ChangeItem(
                    org_id=org_id,
                    request_id=request.id,
                    position=position,
                    op=ChangeOp.ADD,
                    capability_definition_id=capability.id,
                    after={},
                    decision=ItemDecision.REJECTED if position else None,
                )
            )
        return request.id

    first_id = add_request(people["E02"], 1)
    db.flush()
    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        service.list_pending_reviews(upper_p, db)
        small_count = len(statements)
    finally:
        event.remove(bind, "before_cursor_execute", record)
    for i in range(2, 11):
        add_request(people[("E02", "E01", "E04")[i % 3]], i)
    db.flush()
    event.listen(bind, "before_cursor_execute", record)
    try:
        for p in (mgr, upper_p, owner):
            statements.clear()
            expected = reference(p)
            old_count = len(statements)
            statements.clear()
            actual = service.list_pending_reviews(p, db)
            new_count = len(statements)
            # Safe-batch fields are asserted by the dedicated NERE-2779 tests.
            fields = {"acting_for_name", "has_employee_feedback", "capability_preview"}
            skip = {
                "data": {
                    "__all__": fields | {"safe_batch_eligible", "batch_block_reasons"}
                }
            }
            assert actual.model_dump(exclude=skip) == expected.model_dump(exclude=skip)
            assert new_count <= 12 < old_count
            if p == upper_p:
                assert new_count == small_count
                assert any(
                    r.id == first_id and r.can_decide and r.item_count == 1
                    for r in actual.data
                )
                assert any(
                    r.subject_employee_id == upper_p.employee_id
                    and not r.can_decide
                    and r.unavailable_reason
                    for r in actual.data
                )
                print(  # noqa: T201
                    f"pending inbox: {old_count} -> {new_count} SQL statements; small batch {small_count}"
                )
            if p == owner:
                assert first_id not in {r.id for r in actual.data}
            if p == mgr:
                assert any(r.id == first_id and r.can_decide for r in actual.data)
                assert all(
                    r.subject_employee_id != mgr.employee_id for r in actual.data
                )
    finally:
        event.remove(bind, "before_cursor_execute", record)


def _versions(db: Session, org_id: UUID) -> int:
    return db.exec(
        select(func.count())
        .select_from(ProfileVersion)
        .where(ProfileVersion.org_id == org_id)
    ).one()


def _approve(client: TestClient, demo: tuple, request: Any) -> dict:
    response = client.post(
        f"{demo[0]}/reviews/{request.id}/decisions",
        headers=demo[2]["manager"],
        json={
            "revision": request.revision,
            "decisions": [d.model_dump(mode="json") for d in values(request)],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


ITEM = {"statement": "合成新增", "owner_statement": "合成依据", "level": "routine"}


def _batch(c, demo, rs, role="manager", bump=0, **body):  # noqa: ANN001, ANN003, ANN202
    items = [{"request_id": str(r.id), "revision": r.revision + bump} for r in rs]
    json = {"items": items, "confirmed": True, **body}
    return c.post(f"{demo[0]}/reviews/batch-approve", headers=demo[2][role], json=json)


def _add(key: str) -> list[dict]:
    return [{"op": "add", "capability_key": key, **ITEM}]


@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("clean", 200),
        ("objection", 422),
        ("objection_mixed", 422),
        ("same_subject", 422),
        ("appeal", 422),
        ("handover", 422),
        ("unconfirmed", 422),
        ("numeric_confirmed", 422),
        ("stale", 409),
        ("self", 403),
        ("outsider", 403),
        ("outsider_stale", 403),
    ],
)
def test_batch_approve_server_whitelist_nere2779(
    demo: tuple, client: TestClient, db: Session, case: str, status: int
) -> None:
    owner, request = pending(
        db, demo, role="manager.platform" if case == "self" else "employee.platform"
    )
    batch = [request]
    item = db.get(ChangeItem, request.items[0].id)
    if case.startswith("objection"):
        item.objection = "我不同意这条判断"
    if case == "objection_mixed":  # one unsafe request rejects the whole batch
        batch.insert(0, pending(db, demo, items=_add("technical_docs"))[1])
    if (
        case == "same_subject"
    ):  # NERE-2819: two versions for one person block each other's rollback
        batch.append(pending(db, demo, items=_add("technical_docs"))[1])
    if case == "appeal":
        db.add(
            ReviewAppeal(
                org_id=owner.org_id,
                request_id=request.id,
                item_id=item.id,
                employee_id=owner.employee_id,
                reason="合成申诉",
            )
        )
    if case == "handover":
        db.get(
            ProfileChangeRequest, request.id
        ).submitted_via = SubmissionVia.ADMIN_HANDOVER
    db.commit()
    before = _versions(db, owner.org_id)
    if case in ("clean", "objection", "appeal", "handover"):
        data = client.get(f"{demo[0]}/reviews", headers=demo[2]["manager"]).json()[
            "data"
        ]
        row = next(r for r in data if r["id"] == str(request.id))
        assert row["safe_batch_eligible"] is (case == "clean")
        assert bool(row["batch_block_reasons"]) is (case != "clean")
        assert row["has_employee_feedback"] is (case == "objection")
        assert row["capability_preview"]
    bad = {"unconfirmed": False, "numeric_confirmed": 1}
    role = "admin" if case.startswith("outsider") else "manager"
    stale = int(case.endswith("stale"))
    extra = {"confirmed": bad[case]} if case in bad else {}
    response = _batch(client, demo, batch, role, stale, **extra)
    assert response.status_code == status, response.text
    db.expire_all()
    assert _versions(db, owner.org_id) == before + (case == "clean")
    if case != "clean":  # no partial commit may leave a decision row behind
        ids = [r.id for r in batch]
        assert not db.exec(
            select(ReviewDecision.id).where(col(ReviewDecision.request_id).in_(ids))
        ).first()
    for r in batch:
        assert db.get(ProfileChangeRequest, r.id).status == (
            RequestStatus.APPROVED if case == "clean" else RequestStatus.PENDING_REVIEW
        )
    if case == "clean":
        row = response.json()["data"][0]
        audit = db.get(AuditEvent, UUID(row["audit_event_id"]))
        assert audit.action == "change_request.decided"
        assert row["published_version_id"] == audit.details["published_version_id"]


def test_batch_approve_input_caps_items_nere2819() -> None:
    items = [{"request_id": uuid4(), "revision": 1} for _ in range(51)]
    with pytest.raises(ValidationError):
        BatchApproveInput(items=items, confirmed=True)
    assert len(BatchApproveInput(items=items[:50], confirmed=True).items) == 50


@pytest.mark.parametrize(
    ("kind", "suffix"), [("statement", "（陈述更新）"), ("retract", "（移除判断）")]
)
def test_capability_preview_names_the_real_operation_nere2819(
    demo: tuple, db: Session, kind: str, suffix: str
) -> None:
    owner = actor(db, demo[1]["E02"].org_id, "employee.platform@demo.example.com")
    original = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    assert original.level
    item = (
        {
            "op": "modify",
            "capability_key": "backend_api",
            "statement": f"{original.statement}（补充）",
            "owner_statement": "合成依据",
            "level": original.level,  # same level: only the statement changes
        }
        if kind == "statement"
        else {"op": "retract", "capability_key": "backend_api", "statement": "撤销"}
    )
    _, request = pending(db, demo, items=[item])
    row = next(
        r
        for r in service.list_pending_reviews(manager(db, demo), db).data
        if r.id == request.id
    )
    after = original.level if kind == "statement" else "—"
    assert row.capability_preview[0].endswith(f"{original.level} → {after}{suffix}")


@pytest.mark.parametrize(
    ("who", "status", "coded"),
    [("manager", 403, True), ("admin", 403, False), ("missing", 404, False)],
)
def test_get_review_separates_self_forbidden_and_missing_nere2779(
    demo: tuple, client: TestClient, db: Session, who: str, status: int, coded: bool
) -> None:
    role = "manager.platform" if who == "manager" else "employee.platform"
    _, request = pending(db, demo, role=role)
    headers = {
        **demo[2]["admin" if who == "admin" else "manager"],
        "Origin": settings.FRONTEND_HOST,
    }
    response = client.get(
        f"{demo[0]}/reviews/{uuid4() if who == 'missing' else request.id}",
        headers=headers,
    )
    assert response.status_code == status
    assert (response.headers.get("X-Error-Code") == "self_approval_forbidden") is coded
    if coded:  # cross-origin web clients must be able to read the code
        exposed = response.headers["Access-Control-Expose-Headers"].lower().split(",")
        assert "x-error-code" in {name.strip() for name in exposed}


@pytest.mark.parametrize("case", ["ok", "newer_version", "expired", "twice", "self"])
def test_rollback_decision_is_append_only_nere2779(
    demo: tuple, client: TestClient, db: Session, case: str
) -> None:
    url, _, auth = demo
    owner, request = pending(db, demo)
    original = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    _approve(client, demo, request)
    published = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    event_row = db.exec(
        select(AuditEvent).where(
            AuditEvent.action == "change_request.decided",
            AuditEvent.target_id == str(request.id),
        )
    ).one()
    assert event_row.details["restorable_claims"] == [
        {
            "capability_key": "backend_api",
            "published_claim_id": str(published.id),
            "target_claim_id": str(original.id),
        }
    ]
    if case == "newer_version":
        _approve(
            client,
            demo,
            pending(
                db,
                demo,
                items=[{"op": "modify", "capability_key": "backend_api", **ITEM}],
            )[1],
        )
    if case == "expired":
        event_row.created_at = utc_now() - timedelta(hours=25)
    if case == "self":  # an admin who owns the profile may not roll it back
        member = db.exec(
            select(OrgMembership).where(
                OrgMembership.org_id == owner.org_id,
                OrgMembership.user_id == owner.user_id,
            )
        ).one()
        db.add(
            RoleGrant(org_id=owner.org_id, membership_id=member.id, role=Role.ORG_ADMIN)
        )
    db.commit()

    def counts() -> tuple[int, ...]:
        models = (Evidence, ProfileClaim, ProfileVersion, ClaimEvidence)
        return tuple(
            db.exec(
                select(func.count()).select_from(m).where(m.org_id == owner.org_id)
            ).one()
            for m in models
        )

    def rollback() -> Any:
        db.expire_all()
        headers = auth["employee" if case == "self" else "admin"]
        return client.post(
            f"{url}/audit-events/{event_row.id}/rollback", headers=headers
        )

    before, result = counts(), rollback()
    if case == "twice":
        assert result.status_code == 200
        before, result = counts(), rollback()
    assert result.status_code == {"ok": 200, "self": 403}.get(case, 409), result.text
    after = counts()
    if case != "ok":
        assert after == before
        return
    assert (after[0], after[1] - 1, after[2] - 1) == (before[0], before[1], before[2])
    assert after[3] > before[3]
    restored = current_claims(db, owner.org_id, owner.employee_id)["backend_api"]
    assert restored.supersedes_claim_id == published.id
    assert restored.statement == original.statement
    assert db.get(ProfileClaim, published.id).statement == published.statement
    params = {"action": event_row.action}
    listed = client.get(
        f"{url}/audit-events", headers=auth["admin"], params=params
    ).json()["data"]
    assert next(e for e in listed if e["id"] == str(event_row.id))["rolled_back"]
    assert db.exec(
        select(InboxItem).where(
            InboxItem.recipient_employee_id == owner.employee_id,
            InboxItem.kind == InboxKind.PROFILE_EDITED,
            col(InboxItem.message).contains("撤回"),
        )
    ).first()


def test_reverse_batches_do_not_deadlock_nere2779(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, people = demo[1]["E02"].org_id, demo[1]
    user = User(
        username=str(uuid4()), email=f"{uuid4()}@example.com", hashed_password="unused"
    )
    db.add(user)
    db.flush()
    db.add(OrgMembership(org_id=org_id, user_id=user.id, employee_id=people["E03"].id))
    db.commit()
    keys = [c.key for c in list_capabilities(db, org_id, get_schema(db, org_id).id)]
    owners = {
        "E02": actor(db, org_id, "employee.platform@demo.example.com"),
        "E03": get_org_principal(org_id, user, db),
    }
    ids = {}
    for code, who in owners.items():
        free = [k for k in keys if k not in current_claims(db, org_id, people[code].id)]
        ids[code] = [
            pending(db, demo, principal=who, items=_add(k))[1] for k in free[:2]
        ]
    batches = [(ids["E02"][0], ids["E03"][0]), (ids["E03"][1], ids["E02"][1])]
    real, mgr, barrier = service.decide, manager(db, demo), Barrier(2)
    reached, which = (Event(), Event()), threading.local()

    def slow(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        if not reached[which.index].is_set():
            # First decide done: this batch now holds its first employee lock.
            reached[which.index].set()
            # Wait (bounded) until the other batch holds its own first lock too;
            # with correct lock ordering it is blocked behind us and we just time out.
            reached[1 - which.index].wait(timeout=0.15)
            time.sleep(0.02)  # let the peer move on to the lock we hold
        return result

    monkeypatch.setattr(service, "decide", slow)

    def run(index: int, batch: tuple) -> int:
        which.index = index
        body = BatchApproveInput(
            items=[{"request_id": r.id, "revision": r.revision} for r in batch],
            confirmed=True,
        )
        with Session(engine) as session:
            barrier.wait(timeout=15)
            published = len(service.batch_approve(mgr, session, body).data)
            session.commit()
            return published

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, range(2), batches)) == [2, 2]
