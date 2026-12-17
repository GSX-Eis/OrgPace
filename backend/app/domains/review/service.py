from collections import defaultdict
from typing import NamedTuple
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.authz.review import review_access
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capability.models import CapabilityDefinition
from app.domains.capability.schemas import CapabilityPublic
from app.domains.capability.service import get_schema, level_exists, list_capabilities
from app.domains.change_request.employee import (
    EmployeeRecordNotFound,
    InvalidItems,
    RequestConflict,
)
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
from app.domains.change_request.schemas import ChangeItemPublic
from app.domains.change_request.service import transition
from app.domains.evidence.models import EvidenceKind, Visibility
from app.domains.evidence.service import (
    EvidenceNotFound,
    append_evidence,
    evidence_access,
    evidence_details,
)
from app.domains.inbox.models import InboxKind
from app.domains.inbox.service import notify
from app.domains.org.models import Department, Employee
from app.domains.org.service import lock_org
from app.domains.profile.models import EvidenceRelation, ProfileClaim
from app.domains.profile.schemas import ClaimEvidencePublic, ClaimPublic
from app.domains.review.models import AppealStatus, ReviewAppeal
from app.domains.review.publish import (
    current_claims,
    current_claims_by_subject,
    effective_evidence,
    item_evidence,
    jira_only,
    publish,
)
from app.domains.review.routing import (
    can_review,
    inbox_review_access,
    review_assignment,
    reviewable_employees,
)
from app.domains.review.schemas import (
    BatchApproveInput,
    BatchApproveResult,
    BatchApproveRow,
    DecisionInput,
    DecisionResult,
    PendingReviews,
    ReviewDetail,
    ReviewItem,
    ReviewSummary,
)
from app.i18n import bilingual, tr, use_locale
from app.models import User


class ReviewForbidden(HTTPException):
    def __init__(self) -> None:
        super().__init__(403, "你不是当前审批人，或不能审批本人的请求")


class SelfApprovalForbidden(ReviewForbidden):
    def __init__(self) -> None:
        super().__init__()
        self.detail = "不能审批本人的请求，请由汇报线上级处理"
        self.headers = {"X-Error-Code": "self_approval_forbidden"}


def _user_names(session: Session, user_ids: set[UUID]) -> dict[UUID, str]:
    return {
        id_: full_name or username
        for id_, full_name, username in session.exec(
            select(User.id, User.full_name, User.username).where(
                col(User.id).in_(user_ids)
            )
        ).all()
    }


def _approval_blocker(
    definition: CapabilityDefinition | None,
    before: ProfileClaim | None,
    target_claim_id: UUID | None,
    after: dict[str, JsonValue] | None,
) -> str | None:
    if definition is None:
        return tr("能力编码不在当前启用的词典中")
    if (before.id if before else None) != target_claim_id:
        return tr("目标判断已被其他请求取代")
    if after and not level_exists(definition.level_rubric, after.get("level")):
        return tr("等级已调整，请拒绝并让员工重新选择")
    return None


def _preview_line(name: str, item: ChangeItem, before: ProfileClaim | None) -> str:
    """One summary line per item; statement-only edits must not look like no-ops."""
    level = before.level if before else None
    after = item.after or {}
    new_level = level if item.op == ChangeOp.ATTACH_EVIDENCE else after.get("level")
    note = (
        tr("仅补充依据")
        if item.op == ChangeOp.ATTACH_EVIDENCE
        else tr("移除判断")
        if item.op == ChangeOp.RETRACT
        else tr("陈述更新")
        if before is not None
        and new_level == level
        and after.get("statement") != before.statement
        else ""
    )
    line = f"{name}：{level or '—'} → {new_level or '—'}"
    return f"{line}（{note}）" if note else line


class _BatchFacts(NamedTuple):
    item_ids: list[UUID]
    preview: list[str]
    has_feedback: bool
    reasons: list[str]


def _batch_facts(
    session: Session,
    principal: Principal,
    requests: list[ProfileChangeRequest],
    reviewers: dict[UUID, UUID | None],
) -> dict[UUID, _BatchFacts]:
    """Batch-load the safe-batch whitelist; empty `reasons` means eligible."""
    org_id = principal.org_id
    rows: dict[UUID, list[tuple[ChangeItem, CapabilityDefinition]]] = defaultdict(list)
    for item, definition in session.exec(
        select(ChangeItem, CapabilityDefinition)
        .join(
            CapabilityDefinition,
            (col(CapabilityDefinition.id) == ChangeItem.capability_definition_id)
            & (col(CapabilityDefinition.org_id) == ChangeItem.org_id),
        )
        .where(
            ChangeItem.org_id == org_id,
            col(ChangeItem.request_id).in_({r.id for r in requests}),
            col(ChangeItem.decision).is_(None),
        )
        .order_by(col(ChangeItem.request_id), col(ChangeItem.position))
    ).all():
        rows[item.request_id].append((item, definition))
    active = {
        c.key: c
        for c in list_capabilities(session, org_id, get_schema(session, org_id).id)
    }
    claims = current_claims_by_subject(
        session, org_id, {r.subject_employee_id for r in requests}
    )
    appealed = set(
        session.exec(
            select(ReviewAppeal.request_id).where(
                ReviewAppeal.org_id == org_id,
                col(ReviewAppeal.request_id).in_({r.id for r in requests}),
                ReviewAppeal.status == AppealStatus.OPEN,
            )
        ).all()
    )
    facts = {}
    for request in requests:
        current, items = claims[request.subject_employee_id], rows[request.id]
        feedback = any((i.objection or "").strip() for i, _ in items)
        blocked = not items or any(
            _approval_blocker(
                active.get(d.key), current.get(d.key), i.target_claim_id, i.after
            )
            for i, d in items
        )
        preview = [
            _preview_line(definition.name, item, current.get(definition.key))
            for item, definition in items
        ]
        reasons = [
            message
            for failed, message in (
                (
                    reviewers.get(request.subject_employee_id) is None,
                    tr("你不是当前审批人，或不能审批本人的请求"),
                ),
                (
                    request.submitted_via == SubmissionVia.ADMIN_HANDOVER,
                    tr("员工尚未过目"),
                ),
                (feedback, tr("含审批前员工反馈，需逐条审阅")),
                (blocked, tr("含不可直接批准的改动，需逐条审阅")),
                (request.id in appealed, tr("存在未结申诉")),
            )
            if failed
        ]
        facts[request.id] = _BatchFacts(
            [i.id for i, _ in items], preview, feedback, reasons
        )
    return facts


def list_pending_reviews(principal: Principal, session: Session) -> PendingReviews:
    data = []
    rows = session.exec(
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
            ProfileChangeRequest.org_id == principal.org_id,
            ProfileChangeRequest.status == RequestStatus.PENDING_REVIEW,
        )
        .order_by(col(ProfileChangeRequest.submitted_at), col(ProfileChangeRequest.id))
    ).all()
    access = inbox_review_access(
        session, principal, {subject.id for _, subject, _ in rows}
    )
    visible = []
    for request, subject, department in rows:
        has_reviewers, reviewer = access.get(subject.id, (False, None))
        if reviewer is not None or (principal.is_org_admin and not has_reviewers):
            visible.append((request, subject, department, has_reviewers, reviewer))
    reviewers = {subject.id: reviewer for _, subject, _, _, reviewer in visible}
    facts = (
        _batch_facts(session, principal, [v[0] for v in visible], reviewers)
        if visible
        else {}
    )
    acting_ids = {r for r in reviewers.values() if r and r != principal.user_id}
    names = _user_names(session, acting_ids) if acting_ids else {}
    for request, subject, department, has_reviewers, reviewer in visible:
        fact = facts[request.id]
        data.append(
            ReviewSummary(
                id=request.id,
                subject_employee_id=subject.id,
                employee_name=subject.display_name,
                department_name=department.name if department else None,
                submitted_at=request.submitted_at,
                submitted_via=request.submitted_via,
                client_name=request.client_name,
                owner_reviewed=request.submitted_via != SubmissionVia.ADMIN_HANDOVER,
                item_count=len(fact.item_ids),
                can_decide=reviewer is not None,
                unavailable_reason=None if has_reviewers else tr("没有可用的审批人"),
                revision=request.revision,
                acting_for_name=names.get(reviewer) if reviewer in acting_ids else None,
                has_employee_feedback=fact.has_feedback,
                capability_preview=fact.preview,
                safe_batch_eligible=not fact.reasons,
                batch_block_reasons=fact.reasons,
            )
        )
    return PendingReviews(data=data, count=len(data))


def _request(
    principal: Principal, session: Session, request_id: UUID, *, lock: bool = False
) -> ProfileChangeRequest:
    query = select(ProfileChangeRequest).where(
        ProfileChangeRequest.org_id == principal.org_id,
        ProfileChangeRequest.id == request_id,
    )
    if lock:
        query = query.with_for_update()
    request = session.exec(
        query.execution_options(populate_existing=True)
    ).one_or_none()
    if request is None:
        raise EmployeeRecordNotFound()
    if principal.employee_id == request.subject_employee_id:
        raise SelfApprovalForbidden()
    return request


def get_review(
    principal: Principal, session: Session, request_id: UUID
) -> ReviewDetail:
    request = _request(principal, session, request_id)
    if not review_access(session, principal, request):
        raise ReviewForbidden()
    schema = get_schema(session, principal.org_id)
    definitions = {
        c.key: c for c in list_capabilities(session, principal.org_id, schema.id)
    }
    current = current_claims(session, principal.org_id, request.subject_employee_id)
    rows = session.exec(
        select(ChangeItem, CapabilityDefinition)
        .join(
            CapabilityDefinition,
            (col(CapabilityDefinition.id) == ChangeItem.capability_definition_id)
            & (col(CapabilityDefinition.org_id) == ChangeItem.org_id),
        )
        .where(
            ChangeItem.org_id == principal.org_id,
            ChangeItem.request_id == request.id,
            col(ChangeItem.decision).is_(None),
        )
        .order_by(col(ChangeItem.position))
    ).all()
    evidence_by_item = {row.id: item_evidence(session, row) for row, _ in rows}
    evidence_ids = {id_ for evidence in evidence_by_item.values() for id_ in evidence}
    access = evidence_access(
        session,
        principal,
        evidence_ids,
        review_permissions={request.id: True},
    )
    if evidence_ids != set(access):
        raise EvidenceNotFound()
    review_scope = {
        (ev_id, capability.key)
        for row, capability in rows
        for ev_id in evidence_by_item[row.id]
    }
    details = evidence_details(
        session,
        principal,
        access,
        review_subject_id=request.subject_employee_id,
        review_scope=review_scope or None,
    )
    result = []
    for row, capability in rows:
        evidence = evidence_by_item[row.id]
        item = ChangeItemPublic.model_validate(
            row, update={"capability": CapabilityPublic.model_validate(capability)}
        )
        item.evidence = [
            ClaimEvidencePublic(
                evidence_id=id_,
                kind=details[id_].kind,
                status=details[id_].status,
                title=details[id_].title,
                occurred_at=details[id_].occurred_at,
                relation=evidence[id_][1],
                redacted=details[id_].redacted,
            )
            for id_ in sorted(evidence)
            if id_ in details
        ]
        before = current.get(item.capability.key)
        definition = definitions.get(item.capability.key)
        reason = _approval_blocker(definition, before, item.target_claim_id, row.after)
        result.append(
            ReviewItem(
                before=ClaimPublic.model_validate(before) if before else None,
                after=item,
                evidence=[details[id_] for id_ in evidence if id_ in details],
                jira_only=jira_only(effective_evidence(session, row, before, evidence)),
                approvable=reason is None,
                approval_blocked_reason=reason,
            )
        )
    represented_user_id = can_review(session, principal, request.subject_employee_id)
    manager = (
        session.get(User, represented_user_id)
        if represented_user_id and represented_user_id != principal.user_id
        else None
    )
    return ReviewDetail(
        id=request.id,
        revision=request.revision,
        items=result,
        submitted_via=request.submitted_via,
        client_name=request.client_name,
        owner_reviewed=request.submitted_via != SubmissionVia.ADMIN_HANDOVER,
        acting_for_name=(manager.full_name or manager.username) if manager else None,
        assignment_reason=(
            None
            if manager
            else review_assignment(
                session, principal.org_id, request.subject_employee_id
            )[1]
        ),
    )


def validate_decisions(preview: ReviewDetail, decisions: list[DecisionInput]) -> None:
    inputs = {d.item_id: d for d in decisions}
    if len(inputs) != len(decisions) or set(inputs) != {
        i.after.id for i in preview.items
    }:
        raise InvalidItems(
            [{"index": 0, "message": tr("必须逐项决定所有尚未决定的改动，不能重复")}]
        )
    for index, review_item in enumerate(preview.items):
        value = inputs[review_item.after.id]
        if value.decision != ItemDecision.APPROVED and not (value.reason or "").strip():
            raise InvalidItems([{"index": index, "message": tr("拒绝必须填写原因")}])
        if value.decision == ItemDecision.APPROVED and not review_item.approvable:
            raise InvalidItems(
                [
                    {
                        "index": index,
                        "message": review_item.approval_blocked_reason
                        or tr("不能批准"),
                    }
                ]
            )


def decide(
    principal: Principal,
    session: Session,
    request_id: UUID,
    revision: int,
    decisions: list[DecisionInput],
    comment: str | None = None,
    via: ReviewVia = ReviewVia.WEB,
    client_name: str | None = None,
) -> DecisionResult:
    # Dictionary saves take the exclusive organization lock before remapping requests.
    lock_org(session, principal.org_id, read=True)
    request = _request(principal, session, request_id, lock=True)
    reviewer = can_review(session, principal, request.subject_employee_id)
    if (
        via
        not in (
            ReviewVia.WEB,
            ReviewVia.MCP,
            ReviewVia.IM,
            ReviewVia.BOT,
        )
        or reviewer is None
    ):
        raise ReviewForbidden()
    if request.revision != revision or request.status != RequestStatus.PENDING_REVIEW:
        raise RequestConflict("内容已更新，请刷新查看")
    subject_emp = session.exec(
        select(Employee)
        .where(
            Employee.org_id == principal.org_id,
            Employee.id == request.subject_employee_id,
        )
        .with_for_update()
    ).one()
    preview = get_review(principal, session, request.id)
    rows = session.exec(
        select(ChangeItem)
        .where(
            ChangeItem.org_id == principal.org_id, ChangeItem.request_id == request.id
        )
        .order_by(col(ChangeItem.position))
    ).all()
    inputs = {d.item_id: d for d in decisions}
    validate_decisions(preview, decisions)
    decision = ReviewDecision(
        org_id=principal.org_id,
        request_id=request.id,
        reviewer_user_id=principal.user_id,
        acting_for_user_id=reviewer if reviewer != principal.user_id else None,
        via=via,
        client_name=client_name,
        comment=comment,
        request_revision=revision,
    )
    session.add(decision)
    session.flush()
    pending_rows = [i for i in rows if i.decision is None]
    for item in pending_rows:
        value = inputs[item.id]
        item.decision, item.decision_reason, item.review_decision_id = (
            value.decision,
            value.reason,
            decision.id,
        )
    approved = [i for i in pending_rows if i.decision == ItemDecision.APPROVED]
    rejected = [i for i in rows if i.decision == ItemDecision.REJECTED]
    version = publish(session, request, approved, decision) if approved else None
    draft = None
    if rejected:
        draft = ProfileChangeRequest(
            org_id=request.org_id,
            subject_employee_id=request.subject_employee_id,
            parent_request_id=request.id,
            origin=RequestOrigin.CORRECTION,
            status=RequestStatus.DRAFT,
            author=request.author,
            base_version_id=version.id if version else request.base_version_id,
        )
        session.add(draft)
        session.flush()
        for position, original in enumerate(rejected):
            item = ChangeItem(
                **original.model_dump(
                    exclude={
                        "id",
                        "created_at",
                        "request_id",
                        "position",
                        "decision",
                        "review_decision_id",
                        "published_claim_id",
                    }
                ),
                request_id=draft.id,
                position=position,
            )
            session.add(item)
            session.flush()
            session.add_all(
                [
                    ChangeItemEvidence(
                        org_id=request.org_id,
                        item_id=item.id,
                        evidence_id=id_,
                        relation=relation,
                    )
                    for id_, (_, relation) in item_evidence(session, original).items()
                ]
            )
        rej_zh, rej_en = bilingual(
            "部分改动已被拒绝，请修改草稿后重新提交"
            if approved
            else "改动已被拒绝，请修改草稿后重新提交"
        )
        notify(
            session,
            draft,
            InboxKind.STATUS_CHANGED,
            rej_zh,
            message_en=rej_en,
        )
    status = (
        RequestStatus.APPROVED
        if any(i.decision == ItemDecision.APPROVED for i in rows)
        else RequestStatus.REJECTED
    )
    transition(request, status)
    request.decided_at = utc_now()
    reason_items = [i for i in pending_rows if (i.decision_reason or "").strip()]
    if (comment or "").strip() or reason_items:
        evidence, _ = append_evidence(
            session,
            org_id=request.org_id,
            subject_employee_id=request.subject_employee_id,
            kind=EvidenceKind.MANAGER_REVIEW,
            source="manager_review",
            source_ref=str(decision.id),
            title="画像审批意见",
            content={
                "comment": comment,
                "reasons": [
                    {"item_id": str(i.id), "reason": i.decision_reason}
                    for i in reason_items
                ],
            },
            visibility=Visibility.RESTRICTED,
            provenance={
                "request_id": str(request.id),
                "decision_id": str(decision.id),
                "via": via.value,
            },
        )
        session.add_all(
            [
                ChangeItemEvidence(
                    org_id=request.org_id,
                    item_id=i.id,
                    evidence_id=evidence.id,
                    relation=EvidenceRelation.CONTEXT,
                )
                for i in (pending_rows if (comment or "").strip() else reason_items)
            ]
        )
    keys = {i.after.id: i.after.capability.key for i in preview.items}
    audit = record_audit(
        session,
        org_id=request.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="change_request.decided",
        target_type="profile_change_request",
        target_id=str(request.id),
        details={
            "decision_id": str(decision.id),
            "via": via.value,
            "client_name": client_name,
            "subject_employee_id": str(request.subject_employee_id),
            "published_version_id": str(version.id) if version else None,
            "previous_version_id": str(version.supersedes_version_id)
            if version and version.supersedes_version_id
            else None,
            "restorable_claims": [
                {
                    "capability_key": keys[i.id],
                    "published_claim_id": str(i.published_claim_id),
                    "target_claim_id": str(i.target_claim_id)
                    if i.target_claim_id
                    else None,
                }
                for i in approved
            ],
            "acting_for_user_id": str(decision.acting_for_user_id)
            if decision.acting_for_user_id
            else None,
            **(
                {"delegation_mode": "org_hierarchy"}
                if decision.acting_for_user_id
                else {}
            ),
        },
    )
    dec_zh, dec_en = bilingual("画像请求已完成审批，请查看逐项结果")
    notify(session, request, InboxKind.DECIDED, dec_zh, message_en=dec_en)
    if decision.acting_for_user_id is not None:
        assert principal.user_id is not None
        actor_emp_name = (
            session.exec(
                select(Employee.display_name).where(
                    Employee.org_id == request.org_id,
                    Employee.id == principal.employee_id,
                )
            ).one_or_none()
            if principal.employee_id is not None
            else None
        )
        actor_user = session.get(User, principal.user_id)
        actor_name = actor_emp_name or (
            (actor_user.full_name or actor_user.username)
            if actor_user is not None
            else None
        )
        with use_locale("zh-CN"):
            del_zh = tr(
                "员工 {subject} 的画像请求已由上级 {actor} 代为审批",
                subject=subject_emp.display_name,
                actor=actor_name or tr("上级审批人"),
            )
        with use_locale("en"):
            del_en = tr(
                "员工 {subject} 的画像请求已由上级 {actor} 代为审批",
                subject=subject_emp.display_name,
                actor=actor_name or tr("上级审批人"),
            )
        notify(
            session,
            request,
            InboxKind.DECIDED,
            del_zh,
            recipient_user_id=decision.acting_for_user_id,
            message_en=del_en,
        )
    session.flush()
    return DecisionResult(
        request_id=request.id,
        decision_id=decision.id,
        status=request.status,
        revision=request.revision,
        published_version_id=version.id if version else None,
        returned_request_id=draft.id if draft else None,
        audit_event_id=audit.id,
    )


def batch_approve(
    principal: Principal, session: Session, body: BatchApproveInput
) -> BatchApproveResult:
    """Approve only server-verified low-risk requests; one failure rejects the batch."""
    lock_org(session, principal.org_id, read=True)
    revisions = {i.request_id: i.revision for i in body.items}
    # Lock in id order so concurrent batches cannot deadlock each other.
    requests = [
        _request(principal, session, id_, lock=True) for id_ in sorted(revisions)
    ]
    reviewers = reviewable_employees(
        session, principal, {r.subject_employee_id for r in requests}
    )
    # Authority first, so a stranger cannot probe request state through 409s.
    if any(reviewers.get(r.subject_employee_id) is None for r in requests):
        raise ReviewForbidden()
    if any(
        r.revision != revisions[r.id] or r.status != RequestStatus.PENDING_REVIEW
        for r in requests
    ):
        raise RequestConflict("内容已更新，请刷新查看")
    # decide() locks employees too; take them in id order so batches cannot deadlock.
    session.exec(
        select(Employee.id)
        .where(
            Employee.org_id == principal.org_id,
            col(Employee.id).in_({r.subject_employee_id for r in requests}),
        )
        .order_by(col(Employee.id))
        .with_for_update()
    ).all()
    by_id = {r.id: r for r in requests}
    subjects: set[UUID] = set()
    for index, item in enumerate(body.items):
        # A second version for the same person would block the first one's 24h rollback.
        if (subject := by_id[item.request_id].subject_employee_id) in subjects:
            raise InvalidItems(
                [
                    {
                        "index": index,
                        "message": tr("同一员工在一次批量中只能包含一项请求"),
                    }
                ]
            )
        subjects.add(subject)
    facts = _batch_facts(session, principal, requests, reviewers)
    errors: list[dict[str, int | str]] = [
        {"index": index, "message": reason}
        for index, item in enumerate(body.items)
        for reason in facts[item.request_id].reasons
    ]
    if errors:
        raise InvalidItems(errors)
    names = _user_names(
        session, {u for u in reviewers.values() if u} - {principal.user_id}
    )
    rows = []
    for item in body.items:
        result = decide(
            principal,
            session,
            item.request_id,
            item.revision,
            [
                DecisionInput(item_id=id_, decision=ItemDecision.APPROVED)
                for id_ in facts[item.request_id].item_ids
            ],
        )
        reviewer = reviewers[by_id[item.request_id].subject_employee_id]
        rows.append(
            BatchApproveRow(
                request_id=result.request_id,
                decision_id=result.decision_id,
                published_version_id=result.published_version_id,
                audit_event_id=result.audit_event_id,
                acting_for_name=names.get(reviewer) if reviewer else None,
            )
        )
    return BatchApproveResult(data=rows)
