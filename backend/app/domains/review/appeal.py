from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import case
from sqlmodel import Session, col, select

from app.authz.deps import OrgAdminRequired
from app.authz.principal import Principal
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capability.models import CapabilityDefinition
from app.domains.change_request import employee
from app.domains.change_request.models import (
    ChangeItem,
    ChangeItemEvidence,
    ChangeOp,
    ProfileChangeRequest,
    RequestOrigin,
    RequestStatus,
    ReviewDecision,
)
from app.domains.inbox.models import InboxKind
from app.domains.inbox.service import notify
from app.domains.org.models import Employee
from app.domains.profile.models import ProfileClaim
from app.domains.review.appeal_schemas import (
    AppealPublic,
    AppealResolution,
    ResolveAppealInput,
)
from app.domains.review.models import AppealStatus, ReviewAppeal
from app.i18n import bilingual


class AppealDisabled(HTTPException):
    def __init__(self) -> None:
        super().__init__(410, "已取消被拒申诉流程，请修改后重新提交")


class SelfAppealResolutionForbidden(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            403,
            "不能处理自己提出的申诉，请由另一位企业管理员处理",
            headers={"X-Error-Code": "self_approval_forbidden"},
        )


def check_resolution_permission(
    principal: Principal, row: ReviewAppeal | AppealPublic
) -> None:
    if not principal.is_org_admin:
        raise OrgAdminRequired()
    if principal.employee_id == row.employee_id:
        raise SelfAppealResolutionForbidden()


def _audit(session: Session, principal: Principal, row: ReviewAppeal) -> None:
    record_audit(
        session,
        org_id=principal.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action=f"appeal.{row.status.value}",
        target_type="review_appeal",
        target_id=str(row.id),
        details={"request_id": str(row.request_id), "item_id": str(row.item_id)},
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def with_names(
    session: Session, principal: Principal, items: list[AppealPublic]
) -> list[AppealPublic]:
    """Attach display names so the admin queue needs no per-row lookups."""
    if not items:
        return []
    org = principal.org_id
    rows = {
        row[0]: row
        for row in session.exec(
            select(
                ReviewAppeal.id,
                Employee.display_name,
                CapabilityDefinition.name,
                ChangeItem,
            ).where(
                ReviewAppeal.org_id == org,
                col(ReviewAppeal.id).in_([i.id for i in items]),
                Employee.org_id == org,
                Employee.id == ReviewAppeal.employee_id,
                ChangeItem.org_id == org,
                ChangeItem.id == ReviewAppeal.item_id,
                CapabilityDefinition.org_id == org,
                CapabilityDefinition.id == ChangeItem.capability_definition_id,
            )
        ).all()
    }
    before = {
        claim.id: claim
        for claim in session.exec(
            select(ProfileClaim).where(
                ProfileClaim.org_id == org,
                col(ProfileClaim.id).in_(
                    {
                        r[3].target_claim_id
                        for r in rows.values()
                        if r[3].target_claim_id
                    }
                ),
            )
        ).all()
    }
    for item in items:
        if item.id not in rows:
            continue
        _, item.employee_name, item.capability_name, changed = rows[item.id]
        old = before.get(changed.target_claim_id) if changed.target_claim_id else None
        new = changed.after or {}
        item.before_level = old.level if old else None
        item.before_statement = old.statement if old else None
        if changed.op == ChangeOp.ATTACH_EVIDENCE:  # judgment itself is unchanged
            item.after_level, item.after_statement = (
                item.before_level,
                item.before_statement,
            )
        else:
            item.after_level = _text(new.get("level"))
            item.after_statement = _text(new.get("statement"))
        item.employee_feedback = changed.objection
    return items


def appeal_decision(
    principal: Principal,
    session: Session,
    request_id: UUID,
    item_id: UUID,
    reason: str,
) -> AppealPublic:
    del principal, session, request_id, item_id, reason
    raise AppealDisabled()


def read_appeal(
    principal: Principal, session: Session, appeal_id: UUID
) -> AppealPublic:
    row = session.exec(
        select(ReviewAppeal).where(
            ReviewAppeal.org_id == principal.org_id,
            ReviewAppeal.id == appeal_id,
        )
    ).one_or_none()
    if row is None:
        raise employee.EmployeeRecordNotFound()
    item = session.exec(
        select(ChangeItem).where(
            ChangeItem.org_id == principal.org_id,
            ChangeItem.id == row.item_id,
        )
    ).one()
    decision = session.exec(
        select(ReviewDecision).where(
            ReviewDecision.org_id == principal.org_id,
            ReviewDecision.id == item.review_decision_id,
        )
    ).one()
    if not (
        principal.is_org_admin
        or principal.employee_id == row.employee_id
        or principal.user_id is not None
        and principal.user_id
        in (decision.reviewer_user_id, decision.acting_for_user_id)
    ):
        raise employee.EmployeeRecordNotFound()
    return with_names(session, principal, [AppealPublic.model_validate(row)])[0]


def list_my_appeals(principal: Principal, session: Session) -> list[AppealPublic]:
    if principal.employee_id is None:
        return []
    rows = [
        AppealPublic.model_validate(row)
        for row in session.exec(
            select(ReviewAppeal)
            .where(
                ReviewAppeal.org_id == principal.org_id,
                ReviewAppeal.employee_id == principal.employee_id,
            )
            .order_by(
                case((col(ReviewAppeal.status) == AppealStatus.OPEN, 0), else_=1),
                col(ReviewAppeal.created_at).desc(),
                col(ReviewAppeal.id).desc(),
            )
        ).all()
    ]
    return with_names(session, principal, rows)


def list_disputes(
    principal: Principal, session: Session, *, employee_id: UUID | None = None
) -> list[AppealPublic]:
    rows = _open_disputes(principal, session, employee_id)
    return with_names(session, principal, rows)


def _open_disputes(
    principal: Principal, session: Session, employee_id: UUID | None
) -> list[AppealPublic]:
    if not principal.is_org_admin:
        raise OrgAdminRequired()
    return [
        AppealPublic.model_validate(row)
        for row in session.exec(
            select(ReviewAppeal)
            .where(
                ReviewAppeal.org_id == principal.org_id,
                ReviewAppeal.status == AppealStatus.OPEN,
                *(
                    [ReviewAppeal.employee_id == employee_id]
                    if employee_id is not None
                    else []
                ),
            )
            .order_by(col(ReviewAppeal.created_at), col(ReviewAppeal.id))
        ).all()
    ]


def resolve_appeal(
    principal: Principal,
    session: Session,
    appeal_id: UUID,
    body: ResolveAppealInput,
) -> AppealResolution:
    if not principal.is_org_admin:
        raise OrgAdminRequired()
    row = session.exec(
        select(ReviewAppeal)
        .where(
            ReviewAppeal.org_id == principal.org_id,
            ReviewAppeal.id == appeal_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise employee.EmployeeRecordNotFound()
    check_resolution_permission(principal, row)
    if row.status != AppealStatus.OPEN:
        raise employee.RequestConflict("申诉已处理")
    request = session.exec(
        select(ProfileChangeRequest).where(
            ProfileChangeRequest.org_id == principal.org_id,
            ProfileChangeRequest.id == row.request_id,
        )
    ).one()
    draft = None
    if body.status == "reopened":
        original = session.exec(
            select(ChangeItem).where(
                ChangeItem.org_id == principal.org_id,
                ChangeItem.id == row.item_id,
            )
        ).one()
        draft = ProfileChangeRequest(
            org_id=principal.org_id,
            subject_employee_id=row.employee_id,
            parent_request_id=request.id,
            origin=RequestOrigin.CORRECTION,
            status=RequestStatus.DRAFT,
            author=request.author,
            base_version_id=request.base_version_id,
        )
        session.add(draft)
        session.flush()
        item = ChangeItem(
            **original.model_dump(
                exclude={
                    "id",
                    "created_at",
                    "request_id",
                    "position",
                    "decision",
                    "decision_reason",
                    "review_decision_id",
                    "published_claim_id",
                }
            ),
            request_id=draft.id,
            position=0,
        )
        session.add(item)
        session.flush()
        session.add_all(
            [
                ChangeItemEvidence(
                    org_id=principal.org_id,
                    item_id=item.id,
                    evidence_id=link.evidence_id,
                    relation=link.relation,
                )
                for link in session.exec(
                    select(ChangeItemEvidence).where(
                        ChangeItemEvidence.org_id == principal.org_id,
                        ChangeItemEvidence.item_id == original.id,
                    )
                ).all()
            ]
        )
    row.status, row.resolved_by_user_id = AppealStatus(body.status), principal.user_id
    row.resolved_at, row.resolution_note = utc_now(), body.reason
    _audit(session, principal, row)
    msg_zh, msg_en = bilingual(
        "申诉已处理：允许重新提交，请修改草稿"
        if draft
        else "申诉已处理：维持原决定，请查看结果"
    )
    notify(
        session,
        draft or request,
        InboxKind.STATUS_CHANGED,
        msg_zh,
        message_en=msg_en,
    )
    session.flush()
    return AppealResolution(
        appeal=with_names(session, principal, [AppealPublic.model_validate(row)])[0],
        draft_request_id=draft.id if draft else None,
    )
