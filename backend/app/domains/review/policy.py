from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool
from sqlmodel import Session, col, select

from app.authz.deps import OrgAdminRequired
from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.audit.rollback import register_policy_restorer
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capability.models import CapabilityDefinition
from app.domains.capability.service import SchemaNotFound, get_schema, list_capabilities
from app.domains.change_request.models import (
    ChangeItem,
    ItemDecision,
    ProfileChangeRequest,
    RequestStatus,
    ReviewDecision,
    ReviewVia,
)
from app.domains.change_request.service import transition
from app.domains.inbox.models import InboxKind
from app.domains.inbox.service import notify
from app.domains.org.service import lock_org
from app.domains.profile.models import AssessmentStatus, ProfileVersion
from app.domains.review.models import ApprovalPolicy
from app.models import User


class PolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    require_manager: StrictBool = True
    category_overrides: dict[str, StrictBool] = Field(
        default_factory=dict, max_length=100
    )
    no_approval_category_overrides: dict[str, StrictBool] = Field(
        default_factory=dict, max_length=100
    )
    owner_review_days: int = Field(default=14, ge=1, le=90, strict=True)


class PolicyPublic(PolicyInput):
    model_config = ConfigDict(extra="ignore")
    version: int = 0
    created_at: datetime | None = None
    created_by_user_id: UUID | None = None
    created_by_name: str | None = None
    changed_fields: list[str] = Field(default_factory=list)


class PolicyView(BaseModel):
    current: PolicyPublic
    categories: list[str]
    history: list[PolicyPublic]


class InvalidPolicy(HTTPException):
    def __init__(self) -> None:
        super().__init__(422, "审批规则包含当前词典中不存在的能力类别")


def read_policy(session: Session, org_id: UUID) -> PolicyPublic:
    row = session.exec(
        select(ApprovalPolicy)
        .where(ApprovalPolicy.org_id == org_id)
        .order_by(col(ApprovalPolicy.version).desc())
    ).first()
    return (
        PolicyPublic.model_validate(row, from_attributes=True)
        if row
        else PolicyPublic()
    )


def read_policy_version(
    session: Session, org_id: UUID, version: int
) -> PolicyPublic | None:
    if version == 0:
        return PolicyPublic()
    row = session.exec(
        select(ApprovalPolicy).where(
            ApprovalPolicy.org_id == org_id, ApprovalPolicy.version == version
        )
    ).one_or_none()
    return PolicyPublic.model_validate(row, from_attributes=True) if row else None


def requires_manager(policy: PolicyInput, category: str | None) -> bool:
    return (
        policy.category_overrides.get(category, policy.require_manager)
        if category
        else policy.require_manager
    )


def allows_no_approval(policy: PolicyInput, category: str | None) -> bool:
    return bool(category and policy.no_approval_category_overrides.get(category, False))


def policy_view(session: Session, org_id: UUID) -> PolicyView:
    try:
        schema = get_schema(session, org_id)
        categories = sorted(
            {
                c.category
                for c in list_capabilities(session, org_id, schema.id)
                if c.category
            }
        )
    except SchemaNotFound:
        categories = []
    history = []
    previous = PolicyInput().model_dump()
    for row, user in session.exec(
        select(ApprovalPolicy, User)
        .join(User, col(User.id) == ApprovalPolicy.created_by_user_id)
        .where(ApprovalPolicy.org_id == org_id)
        .order_by(col(ApprovalPolicy.version))
    ).all():
        current = PolicyInput.model_validate(row, from_attributes=True).model_dump()
        history.append(
            PolicyPublic.model_validate(row, from_attributes=True).model_copy(
                update={
                    "created_by_name": user.full_name or user.email or user.username,
                    "changed_fields": [
                        key for key in current if current[key] != previous[key]
                    ],
                }
            )
        )
        previous = current
    return PolicyView(
        current=history[-1] if history else PolicyPublic(),
        categories=categories,
        history=list(reversed(history)),
    )


def save_policy(
    session: Session,
    principal: Principal,
    body: PolicyInput,
    *,
    commit: bool = True,
    allow_historical_categories: bool = False,
) -> PolicyView:
    if not principal.is_org_admin or principal.user_id is None:
        raise OrgAdminRequired()
    lock_org(session, principal.org_id)
    old = policy_view(session, principal.org_id)
    allowed = (
        set(old.categories)
        | old.current.category_overrides.keys()
        | old.current.no_approval_category_overrides.keys()
    )
    if allow_historical_categories:
        allowed |= {
            cat
            for ver in old.history
            for cat in (
                ver.category_overrides.keys()
                | ver.no_approval_category_overrides.keys()
            )
        }
    if (
        body.category_overrides.keys() | body.no_approval_category_overrides.keys()
    ) - allowed:
        raise InvalidPolicy()
    row = ApprovalPolicy(
        org_id=principal.org_id,
        version=old.current.version + 1,
        created_by_user_id=principal.user_id,
        **body.model_dump(),
    )
    session.add(row)
    record_audit(
        session,
        org_id=principal.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="approval_policy.saved",
        target_type="approval_policy",
        target_id=str(row.id),
        details={
            "version": row.version,
            "before": old.current.model_dump(mode="json"),
            "after": body.model_dump(mode="json"),
        },
    )
    session.flush()
    result = policy_view(session, principal.org_id)
    if commit:
        session.commit()
    return result


def apply_policy(
    session: Session,
    principal: Principal,
    request: ProfileChangeRequest,
    items: list[ChangeItem],
) -> None:
    from app.domains.review.publish import publish

    policy = read_policy(session, principal.org_id)
    categories = dict(
        session.exec(
            select(CapabilityDefinition.id, CapabilityDefinition.category).where(
                CapabilityDefinition.org_id == principal.org_id,
                col(CapabilityDefinition.id).in_(
                    {i.capability_definition_id for i in items}
                ),
            )
        ).all()
    )
    approved = [
        i
        for i in items
        if not requires_manager(policy, categories[i.capability_definition_id])
    ]
    if not approved:
        return
    decision = ReviewDecision(
        org_id=request.org_id,
        request_id=request.id,
        via=ReviewVia.POLICY,
        request_revision=request.revision,
        comment=f"审批规则第 {policy.version} 版",
    )
    session.add(decision)
    session.flush()
    for item in approved:
        item.decision = ItemDecision.APPROVED
        item.review_decision_id = decision.id
    version = publish(session, request, approved, decision)
    if len(approved) == len(items):
        transition(request, RequestStatus.APPROVED)
        request.decided_at = utc_now()
    record_audit(
        session,
        org_id=request.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="change_request.policy_published",
        target_type="profile_change_request",
        target_id=str(request.id),
        details={
            "policy_version": policy.version,
            "decision_id": str(decision.id),
            "version_id": str(version.id),
        },
    )


def publish_no_approval(
    session: Session,
    org_id: UUID,
    request: ProfileChangeRequest,
    items: list[ChangeItem],
    policy_version: int,
    *,
    message: str,
    message_en: str | None = None,
) -> ProfileVersion:
    from app.domains.review.publish import publish

    decision = ReviewDecision(
        org_id=org_id,
        request_id=request.id,
        via=ReviewVia.POLICY,
        request_revision=request.revision,
        comment=f"无需审批规则自动发布（审批规则第 {policy_version} 版）",
    )
    session.add(decision)
    session.flush()
    for item in items:
        item.decision = ItemDecision.APPROVED
        item.review_decision_id = decision.id
        if isinstance(item.after, dict):
            item.after = {
                **item.after,
                "assessment_status": AssessmentStatus.CONFIRMED.value,
            }
    version = publish(session, request, items, decision, confirmed_override=True)
    record_audit(
        session,
        org_id=org_id,
        actor_type=ActorKind.SYSTEM_WORKER,
        actor_id=None,
        action="change_request.no_approval_published",
        target_type="profile_change_request",
        target_id=str(request.id),
        details={
            "rule": "no_approval",
            "note": "无需审批规则自动发布",
            "policy_version": policy_version,
            "origin": request.origin.value,
            "decision_id": str(decision.id),
            "version_id": str(version.id),
        },
    )
    notify(session, request, InboxKind.DECIDED, message, message_en=message_en)
    return version


def _restore_approval_policy(
    session: Session, principal: Principal, before: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    fields = set(PolicyInput.model_fields)
    previous = read_policy(session, principal.org_id).model_dump(
        mode="json", include=fields
    )
    target = PolicyInput.model_validate({k: before[k] for k in fields if k in before})
    save_policy(
        session, principal, target, commit=False, allow_historical_categories=True
    )
    return previous, target.model_dump(mode="json")


register_policy_restorer("approval_policy.saved", _restore_approval_policy)
