import re
from collections.abc import Callable, Collection, Sequence
from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, and_, false, not_, true
from sqlalchemy import select as select_columns
from sqlmodel import Session, col, func, or_, select, update

from app.authz.policies import can_view_employee, can_view_evidence_content
from app.authz.principal import Principal
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capability.models import CapabilityDefinition
from app.domains.change_request.claim import ClaimAfter
from app.domains.change_request.models import (
    ChangeItem,
    ItemDecision,
    ProfileChangeRequest,
    RequestOrigin,
    ReviewDecision,
    ReviewVia,
)
from app.domains.evidence.models import EvidenceKind, Visibility
from app.domains.evidence.service import append_evidence
from app.domains.inbox.models import (
    InboxItem,
    InboxKind,
    InboxTargetType,
    PendingQuestion,
    QuestionStatus,
)
from app.domains.inbox.schemas import (
    AnswerInput,
    InboxChangeClaimSnapshot,
    InboxChangeItemDetail,
    InboxCollabInvitationDetail,
    InboxDetail,
    InboxList,
    InboxProfileRequestDetail,
    InboxPublic,
    InboxReadAllInput,
    InboxReadAllResult,
    InboxWorkloadRequestDetail,
    QuestionPublic,
    QuestionsList,
)
from app.domains.org.models import Employee, EmploymentStatus, OrgMembership
from app.domains.profile.models import ProfileClaim
from app.i18n import current_locale, tr
from app.models import User


class InboxCapacityProvider(Protocol):
    def fetch_rows(
        self,
        session: Session,
        scope: ColumnElement[bool],
        matches: ColumnElement[bool],
        skip: int,
        limit: int,
    ) -> list[tuple[InboxItem, UUID | None]]: ...

    def fetch_one(
        self, session: Session, scope: ColumnElement[bool], inbox_id: UUID
    ) -> tuple[InboxItem, UUID | None] | None: ...

    def link_for(
        self, session: Session, org_id: UUID, inbox_item_id: UUID
    ) -> UUID | None: ...

    def workload_detail(
        self, principal: Principal, session: Session, workload_request_id: UUID
    ) -> InboxWorkloadRequestDetail | None: ...

    def pending_workload(self) -> ColumnElement[bool]:
        """Match items linked to a workload request that is still pending."""
        ...


class ItemAddedHook(Protocol):
    def __call__(
        self,
        session: Session,
        item: InboxItem,
        /,
        *,
        borrow_assignment_id: UUID | None = None,
    ) -> None: ...


ARCHIVED_EXTENSION_NOTICE_MESSAGE = "该历史延期申请功能已归档停用，暂不展示详情"
REDACTED_EXTENSION_RECEIPT_MESSAGE = (
    "一条延期申请已由上级代为审批，受承接部门可见范围限制，暂不展示详情"
)
REDACTED_RT_FEEDBACK_MESSAGE = "一条协作排期预警受当前可见范围或权限限制，暂不展示详情"
type RtFeedbackAuthorizer = Callable[[Principal, Session, InboxItem], bool]
type CollabInvitationProvider = Callable[
    [Principal, Session, UUID], InboxCollabInvitationDetail | None
]
# Viewer roles per collab patch: (is_self_consent, is_manager_approval).
type CollabRolesProvider = Callable[
    [Principal, Session, Collection[UUID]], dict[UUID, tuple[bool, bool]]
]
_capacity_provider: InboxCapacityProvider | None = None
_collab_rt_auth: RtFeedbackAuthorizer | None = None
_collab_invitation_provider: CollabInvitationProvider | None = None
_collab_roles_provider: CollabRolesProvider | None = None
_item_added_hook: ItemAddedHook | None = None


def register_capacity_provider(provider: InboxCapacityProvider) -> None:
    global _capacity_provider
    _capacity_provider = provider


def register_collab_rt_projector(authorizer: RtFeedbackAuthorizer) -> None:
    global _collab_rt_auth
    _collab_rt_auth = authorizer


def register_collab_invitation_provider(provider: CollabInvitationProvider) -> None:
    global _collab_invitation_provider
    _collab_invitation_provider = provider


def register_collab_roles_provider(provider: CollabRolesProvider) -> None:
    global _collab_roles_provider
    _collab_roles_provider = provider


def on_item_added(hook: ItemAddedHook) -> None:
    global _item_added_hook
    _item_added_hook = hook


def add_item(
    session: Session, item: InboxItem, *, borrow_assignment_id: UUID | None = None
) -> None:
    session.add(item)
    session.flush()
    if _item_added_hook is not None:
        _item_added_hook(session, item, borrow_assignment_id=borrow_assignment_id)


def notify(
    session: Session,
    request: ProfileChangeRequest,
    kind: InboxKind,
    message: str,
    recipient_employee_id: UUID | None = None,
    recipient_user_id: UUID | None = None,
    message_en: str | None = None,
) -> None:
    if kind in (InboxKind.SUBMITTED, InboxKind.STATUS_CHANGED, InboxKind.DECIDED):
        now = utc_now()
        session.exec(
            update(InboxItem)
            .where(
                col(InboxItem.org_id) == request.org_id,
                col(InboxItem.request_id) == request.id,
                col(InboxItem.kind).in_(
                    [InboxKind.INITIAL_REVIEW, InboxKind.REVIEW_REQUESTED]
                    if kind != InboxKind.SUBMITTED
                    else [InboxKind.INITIAL_REVIEW]
                ),
                col(InboxItem.done_at).is_(None),
            )
            .values(done_at=now, read_at=func.coalesce(InboxItem.read_at, now))
        )
    add_item(
        session,
        InboxItem(
            org_id=request.org_id,
            recipient_employee_id=None
            if recipient_user_id
            else recipient_employee_id or request.subject_employee_id,
            recipient_user_id=recipient_user_id,
            request_id=request.id,
            kind=kind,
            message=message,
            message_en=message_en,
        ),
    )


def _recipient_scope(principal: Principal) -> ColumnElement[bool]:
    return and_(
        col(InboxItem.org_id) == principal.org_id,
        or_(
            col(InboxItem.recipient_employee_id) == principal.employee_id
            if principal.employee_id
            else False,
            col(InboxItem.recipient_user_id) == principal.user_id
            if principal.user_id
            else False,
        ),
    )


def _pending_item() -> ColumnElement[bool]:
    return and_(
        col(InboxItem.done_at).is_(None),
        or_(
            col(InboxItem.kind).in_(
                [
                    InboxKind.INITIAL_REVIEW,
                    InboxKind.QUESTION,
                    InboxKind.REVIEW_REQUESTED,
                ]
            ),
            and_(
                col(InboxItem.kind) == InboxKind.CAPACITY,
                col(InboxItem.target_type) == InboxTargetType.COLLAB_PATCH,
            ),
            # Unlinked legacy reminders stay in _open_action(): they cannot be closed.
            and_(
                col(InboxItem.kind) == InboxKind.CAPACITY,
                col(InboxItem.target_type) == InboxTargetType.REVIEWS_WORKLOAD,
                _not_archived_extension(),
                _capacity_provider.pending_workload()
                if _capacity_provider is not None
                else false(),
            ),
        ),
    )


def _not_archived_extension() -> ColumnElement[bool]:
    """SQL twin of _is_archived_extension_notice (either language column)."""
    archived = or_(
        *(
            col(InboxItem.message).startswith(x, autoescape=True)
            for x in _ARCHIVED_EXTENSION_MESSAGE_PREFIXES
        ),
        *(
            col(InboxItem.message_en).startswith(x, autoescape=True)
            for x in _ARCHIVED_EXTENSION_EN_PREFIXES
        ),
    )
    # message_en may be NULL, which would turn the whole NOT into NULL.
    return not_(func.coalesce(archived, false()))


def _open_action() -> ColumnElement[bool]:
    """Pending work plus every open workload approval, linked or legacy."""
    legacy = next(
        p for p, t in _LEGACY_CAPACITY_PREFIXES if t == InboxTargetType.REVIEWS_WORKLOAD
    )
    return or_(
        _pending_item(),
        and_(
            col(InboxItem.done_at).is_(None),
            or_(
                and_(
                    col(InboxItem.target_type) == InboxTargetType.REVIEWS_WORKLOAD,
                    _not_archived_extension(),
                ),
                and_(
                    col(InboxItem.kind) == InboxKind.CAPACITY,
                    col(InboxItem.target_type).is_(None),
                    or_(
                        *(
                            col(InboxItem.message).startswith(x, autoescape=True)
                            for x in legacy
                        )
                    ),
                ),
            ),
        ),
    )


def _inbox_filter(filters: InboxReadAllInput) -> ColumnElement[bool]:
    return and_(
        _pending_item() if filters.pending_only else true(),
        # target_type may be NULL, so a bare NOT would drop those notices (NULL).
        not_(func.coalesce(_open_action(), false()))
        if filters.notifications_only
        else true(),
        col(InboxItem.read_at).is_(None) if filters.unread_only else true(),
        col(InboxItem.kind) == filters.kind if filters.kind is not None else true(),
    )


_ARCHIVED_EXTENSION_MESSAGE_PREFIXES = (
    "有延期申请等你审批",
    "延期申请已同意",
    "延期申请已退回",
    "历史延期申请",
    "You have an extension request awaiting approval",
    "Your extension request was approved",
    "Your extension request was returned",
)
_ARCHIVED_EXTENSION_EN_PREFIXES = (
    "You have an extension request awaiting approval",
    "Your extension request was approved",
    "Your extension request was returned",
)


def _is_unlinked_delegated_extension_receipt(item: InboxItem) -> bool:
    return (
        item.kind == InboxKind.CAPACITY
        and item.recipient_user_id is not None
        and item.message.startswith("员工 ")
        and " 的延期申请（" in item.message
        and "）已由上级 " in item.message
        and item.message.endswith(" 代为审批")
    )


def _is_archived_extension_notice(item: InboxItem) -> bool:
    if item.kind != InboxKind.CAPACITY or _is_unlinked_delegated_extension_receipt(
        item
    ):
        return False
    if item.message.startswith(_ARCHIVED_EXTENSION_MESSAGE_PREFIXES):
        return True
    return bool(
        item.message_en and item.message_en.startswith(_ARCHIVED_EXTENSION_EN_PREFIXES)
    )


_LEGACY_DEMAND_LINK_RE = re.compile(
    r"\n/capacity\?tab=(incoming|outgoing)&demand=([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(&plans=1)?$",
    re.IGNORECASE,
)
_LEGACY_CAPACITY_PREFIXES: tuple[tuple[tuple[str, ...], InboxTargetType], ...] = (
    (
        (
            "借调请求（",
            "借调请求待你确认（",
            "Borrow request (",
            "Borrow request awaiting your confirmation (",
        ),
        InboxTargetType.REVIEWS_BORROW,
    ),
    (
        (
            "有负荷调整申请等你审批",
            "You have a workload adjustment request awaiting approval",
        ),
        InboxTargetType.REVIEWS_WORKLOAD,
    ),
    (
        (
            "收到新的协作需求",
            "协作需求收到追问",
            "New collaboration demand received",
            "Collaboration demand received a follow-up",
        ),
        InboxTargetType.REVIEWS_DEMAND,
    ),
    (
        ("协作需求已收到答复", "Collaboration demand received a reply"),
        InboxTargetType.CAPACITY_OUTGOING,
    ),
)


def _resolve_target(
    item: InboxItem,
    workload_request_id: UUID | None,
    *,
    redacted: bool,
) -> tuple[InboxTargetType | None, UUID | None]:
    if redacted:
        return InboxTargetType.CAPACITY, None
    if item.target_type == "collab_rt_feedback":
        return InboxTargetType.CAPACITY, item.target_id
    if item.target_type is not None:
        try:
            return InboxTargetType(item.target_type), item.target_id
        except ValueError:
            pass
    if workload_request_id is not None:
        return InboxTargetType.CAPACITY, None
    if item.kind == InboxKind.ADMIN_TODOS:
        return InboxTargetType.ASSISTANT_ADMIN, None
    if item.kind != InboxKind.CAPACITY:
        return None, None
    if item.message.endswith("\n/capacity?tab=borrows"):
        return InboxTargetType.CAPACITY_BORROWS, None
    if match := _LEGACY_DEMAND_LINK_RE.search(item.message):
        tab, demand_id, plans = match.groups()
        try:
            parsed_id = UUID(demand_id)
        except ValueError:
            parsed_id = None
        if parsed_id is not None:
            target_type = (
                InboxTargetType.CAPACITY_PLANS
                if tab == "incoming" and plans
                else InboxTargetType.CAPACITY_INCOMING
                if tab == "incoming"
                else InboxTargetType.CAPACITY_OUTGOING
            )
            return target_type, parsed_id
    for prefixes, target_type in _LEGACY_CAPACITY_PREFIXES:
        if item.message.startswith(prefixes):
            return target_type, None
    if " 已登记请假（" in item.message or " recorded leave (" in item.message:
        return InboxTargetType.CAPACITY_TEAM, None
    return InboxTargetType.CAPACITY, None


def _to_inbox_public(
    item: InboxItem,
    workload_request_id: UUID | None = None,
    *,
    goal_id: UUID | None = None,
    redacted: bool = False,
    archived_extension: bool = False,
    rt_redacted: bool = False,
    collab_roles: tuple[bool, bool] = (False, False),
) -> InboxPublic:
    displayed_message = (
        item.message_en
        if current_locale.get() == "en" and item.message_en
        else item.message
    )
    any_red = redacted or archived_extension or rt_redacted
    target_type, target_id = _resolve_target(
        item, workload_request_id, redacted=any_red
    )
    if rt_redacted:
        msg = tr(REDACTED_RT_FEEDBACK_MESSAGE)
    elif archived_extension:
        msg = tr(ARCHIVED_EXTENSION_NOTICE_MESSAGE)
    elif redacted:
        msg = tr(REDACTED_EXTENSION_RECEIPT_MESSAGE)
    else:
        msg = displayed_message
    return InboxPublic.model_validate(
        item,
        update={
            "message": msg,
            "workload_request_id": workload_request_id,
            "target_type": target_type,
            "target_id": target_id,
            "goal_id": None if any_red else goal_id,
            "is_self_consent": collab_roles[0],
            "is_manager_approval": collab_roles[1],
        },
    )


def _collab_patch_goals(
    principal: Principal,
    session: Session,
    rows: Sequence[tuple[InboxItem, UUID | None]],
) -> dict[UUID, UUID | None]:
    patch_types = (InboxTargetType.COLLAB_PATCH, InboxTargetType.COLLAB_PATCH_ADJUST)
    patch_ids = sorted(
        {
            item.target_id
            for item, _ in rows
            if item.target_type in patch_types and item.target_id is not None
        }
    )
    if not patch_ids:
        return {}
    from app.domains.collab.models import CollabPatch

    return dict(
        session.exec(
            select(CollabPatch.id, CollabPatch.goal_id).where(
                CollabPatch.org_id == principal.org_id,
                col(CollabPatch.id).in_(patch_ids),
            )
        ).all()
    )


def _open_patch_id(item: InboxItem) -> UUID | None:
    if item.target_type == InboxTargetType.COLLAB_PATCH and item.done_at is None:
        return item.target_id
    return None


def _project_inbox_items(
    principal: Principal,
    session: Session,
    rows: Sequence[tuple[InboxItem, UUID | None]],
) -> list[InboxPublic]:
    projected: list[InboxPublic] = []
    _ca = _collab_rt_auth
    patch_goals = _collab_patch_goals(principal, session, rows)
    open_patch_ids = {pid for item, _ in rows if (pid := _open_patch_id(item))}
    patch_roles = (
        _collab_roles_provider(principal, session, open_patch_ids)
        if open_patch_ids and _collab_roles_provider is not None
        else {}
    )
    for item, wl_id in rows:
        ok_rt = _ca is not None and _ca(principal, session, item)
        rt_red = item.target_type == "collab_rt_feedback" and not ok_rt
        red = _is_unlinked_delegated_extension_receipt(item)
        archived_ext = False if red else _is_archived_extension_notice(item)
        goal_id = (
            patch_goals.get(item.target_id)
            if item.target_type
            in (InboxTargetType.COLLAB_PATCH, InboxTargetType.COLLAB_PATCH_ADJUST)
            and item.target_id is not None
            else None
        )
        it = _to_inbox_public(
            item,
            wl_id,
            goal_id=goal_id,
            redacted=red,
            archived_extension=archived_ext,
            rt_redacted=rt_red,
            collab_roles=patch_roles.get(open_pid, (False, False))
            if (open_pid := _open_patch_id(item))
            else (False, False),
        )
        projected.append(it)
    return projected


def my_inbox(
    principal: Principal,
    session: Session,
    skip: int = 0,
    limit: int = 50,
    *,
    pending_only: bool = False,
    unread_only: bool = False,
    kind: InboxKind | None = None,
    notifications_only: bool = False,
) -> InboxList:
    scope = _recipient_scope(principal)
    matches = _inbox_filter(
        InboxReadAllInput(
            pending_only=pending_only,
            unread_only=unread_only,
            kind=kind,
            notifications_only=notifications_only,
        )
    )
    rows = (
        _capacity_provider.fetch_rows(session, scope, matches, skip, limit)
        if _capacity_provider is not None
        else [
            (row, None)
            for row in session.exec(
                select(InboxItem)
                .where(scope, matches)
                .order_by(col(InboxItem.created_at).desc(), col(InboxItem.id))
                .offset(skip)
                .limit(limit)
            ).all()
        ]
    )
    unread = col(InboxItem.read_at).is_(None)
    total, unread_count, pending_count, count, filtered_unread = (
        session.connection()
        .execute(
            select_columns(
                func.count(),
                func.count().filter(unread),
                func.count().filter(_pending_item()),
                func.count().filter(matches),
                func.count().filter(matches, unread),
            )
            .select_from(InboxItem)
            .where(scope)
        )
        .one()
    )
    return InboxList(
        data=_project_inbox_items(principal, session, rows),
        count=count,
        total_count=total,
        unread_count=unread_count,
        pending_count=pending_count,
        filtered_unread_count=filtered_unread,
    )


def mark_all_read(
    principal: Principal, session: Session, filters: InboxReadAllInput
) -> InboxReadAllResult:
    result = session.exec(
        update(InboxItem)
        .where(
            _recipient_scope(principal),
            _inbox_filter(filters),
            col(InboxItem.read_at).is_(None),
        )
        .values(read_at=utc_now())
    )
    return InboxReadAllResult(updated_count=result.rowcount)


def mark_read(principal: Principal, session: Session, inbox_id: UUID) -> InboxPublic:
    from app.domains.change_request.employee import EmployeeRecordNotFound

    item = session.exec(
        select(InboxItem)
        .where(_recipient_scope(principal), InboxItem.id == inbox_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if item is None:
        raise EmployeeRecordNotFound()
    item.read_at = item.read_at or utc_now()
    session.flush()
    wl_id = (
        _capacity_provider.link_for(session, item.org_id, item.id)
        if _capacity_provider is not None
        else None
    )
    return _project_inbox_items(principal, session, [(item, wl_id)])[0]


def _reviewer_display_name(session: Session, org_id: UUID, user_id: UUID) -> str | None:
    row = session.exec(
        select(Employee.display_name, User.full_name)
        .join(OrgMembership, col(OrgMembership.user_id) == User.id)
        .outerjoin(
            Employee,
            (col(Employee.org_id) == OrgMembership.org_id)
            & (col(Employee.id) == OrgMembership.employee_id),
        )
        .where(OrgMembership.org_id == org_id, OrgMembership.user_id == user_id)
    ).first()
    if row is None:
        return None
    employee_name, full_name = row
    return employee_name or full_name or tr("企业管理员")


def _profile_request_detail(
    principal: Principal, session: Session, request_id: UUID
) -> InboxProfileRequestDetail | None:
    from app.authz.review import review_access

    request = session.exec(
        select(ProfileChangeRequest).where(
            ProfileChangeRequest.org_id == principal.org_id,
            ProfileChangeRequest.id == request_id,
        )
    ).one_or_none()
    if request is None:
        return None
    subject = session.exec(
        select(Employee).where(
            Employee.org_id == principal.org_id,
            Employee.id == request.subject_employee_id,
        )
    ).one_or_none()
    if subject is None:
        return None
    has_review_access = (
        subject.employment_status == EmploymentStatus.ACTIVE
        and review_access(session, principal, request)
    )
    if not has_review_access and not can_view_employee(principal, subject):
        return None
    can_view_restricted = has_review_access or can_view_evidence_content(
        principal, subject_employee=subject, visibility=Visibility.RESTRICTED
    )
    parent_request = None
    if (
        request.parent_request_id is not None
        and request.origin == RequestOrigin.CORRECTION
    ):
        parent_request = session.exec(
            select(ProfileChangeRequest).where(
                ProfileChangeRequest.org_id == principal.org_id,
                ProfileChangeRequest.id == request.parent_request_id,
            )
        ).one_or_none()

    def latest_decision(target_request_id: UUID) -> ReviewDecision | None:
        return session.exec(
            select(ReviewDecision)
            .where(
                ReviewDecision.org_id == principal.org_id,
                ReviewDecision.request_id == target_request_id,
            )
            .order_by(col(ReviewDecision.created_at).desc(), col(ReviewDecision.id))
        ).first()

    decision = latest_decision(request.id)
    if decision is None and parent_request is not None:
        decision = latest_decision(parent_request.id)

    parent_decisions: dict[UUID, ItemDecision] = {}
    if parent_request is not None:
        for parent_item in session.exec(
            select(ChangeItem).where(
                ChangeItem.org_id == principal.org_id,
                ChangeItem.request_id == parent_request.id,
            )
        ).all():
            if parent_item.decision is not None:
                parent_decisions[parent_item.capability_definition_id] = (
                    parent_item.decision
                )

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
        )
        .order_by(col(ChangeItem.position))
    ).all()
    if not can_view_restricted:
        # Callers outside restricted scope can only view already-published items.
        rows = [
            (row, capability)
            for row, capability in rows
            if row.decision == ItemDecision.APPROVED
            and row.published_claim_id is not None
        ]
        if not rows:
            return None
    claim_ids = {row.target_claim_id for row, _ in rows if row.target_claim_id} | {
        row.published_claim_id for row, _ in rows if row.published_claim_id
    }
    claims = (
        {
            claim.id: claim
            for claim in session.exec(
                select(ProfileClaim).where(
                    ProfileClaim.org_id == principal.org_id,
                    col(ProfileClaim.id).in_(claim_ids),
                )
            ).all()
        }
        if claim_ids
        else {}
    )
    reviewer_name: str | None = None
    if decision is not None:
        if decision.via == ReviewVia.POLICY:
            reviewer_name = tr("按规则自动生效")
        elif decision.via == ReviewVia.SYNC:
            reviewer_name = tr("系统同步")
        elif can_view_restricted and decision.reviewer_user_id is not None:
            reviewer_name = _reviewer_display_name(
                session, principal.org_id, decision.reviewer_user_id
            )

    items: list[InboxChangeItemDetail] = []
    for row, capability in rows:
        item_decision = row.decision or parent_decisions.get(
            row.capability_definition_id
        )
        before_claim = claims.get(row.target_claim_id) if row.target_claim_id else None
        before = (
            InboxChangeClaimSnapshot(
                level=before_claim.level,
                statement=before_claim.statement,
                assessment_status=before_claim.assessment_status,
            )
            if before_claim is not None
            else None
        )
        after: InboxChangeClaimSnapshot | None = None
        if row.after is not None:
            parsed_after = ClaimAfter.model_validate(row.after)
            published_claim = (
                claims.get(row.published_claim_id) if row.published_claim_id else None
            )
            after = InboxChangeClaimSnapshot(
                level=parsed_after.level,
                statement=(
                    parsed_after.statement
                    if (can_view_restricted or item_decision == ItemDecision.APPROVED)
                    else tr("未发布的陈述仅本人、管辖经理和审批人可见")
                ),
                assessment_status=(
                    published_claim.assessment_status
                    if published_claim is not None
                    else parsed_after.assessment_status
                ),
            )
        items.append(
            InboxChangeItemDetail(
                id=row.id,
                op=row.op,
                capability_name=capability.name,
                capability_level_rubric=capability.level_rubric or {},
                before=before,
                after=after,
                decision=item_decision,
                decision_reason=row.decision_reason if can_view_restricted else None,
            )
        )
    decided_at = (
        decision.created_at
        if decision is not None
        else (
            parent_request.decided_at
            if parent_request is not None and request.decided_at is None
            else request.decided_at
        )
    )
    return InboxProfileRequestDetail(
        request_id=request.id,
        status=request.status,
        origin=request.origin,
        decided_at=decided_at,
        reviewer_name=reviewer_name,
        decision_comment=(
            decision.comment if (decision is not None and can_view_restricted) else None
        ),
        items=items,
    )


def read_inbox_detail(
    principal: Principal, session: Session, inbox_id: UUID
) -> InboxDetail:
    from app.domains.change_request.employee import EmployeeRecordNotFound

    scope = _recipient_scope(principal)
    if _capacity_provider is not None:
        found = _capacity_provider.fetch_one(session, scope, inbox_id)
    else:
        item_only = session.exec(
            select(InboxItem).where(scope, InboxItem.id == inbox_id)
        ).one_or_none()
        found = (item_only, None) if item_only is not None else None
    if found is None:
        raise EmployeeRecordNotFound()
    item, workload_request_id = found
    projected = _project_inbox_items(principal, session, [(item, workload_request_id)])[
        0
    ]
    collab_invitation = (
        _collab_invitation_provider(principal, session, projected.target_id)
        if (
            _collab_invitation_provider is not None
            and projected.target_type == InboxTargetType.COLLAB_PATCH
            and projected.target_id is not None
        )
        else None
    )
    return InboxDetail(
        item=projected,
        profile_request=(
            _profile_request_detail(principal, session, item.request_id)
            if item.request_id is not None
            else None
        ),
        workload_request=(
            _capacity_provider.workload_detail(principal, session, workload_request_id)
            if (_capacity_provider is not None and workload_request_id is not None)
            else None
        ),
        collab_invitation=collab_invitation,
    )


def get_pending_questions(
    principal: Principal, session: Session, skip: int = 0, limit: int = 50
) -> QuestionsList:
    from app.domains.change_request.employee import employee_id

    query = select(PendingQuestion).where(
        PendingQuestion.org_id == principal.org_id,
        PendingQuestion.target_employee_id == employee_id(principal),
        PendingQuestion.status == QuestionStatus.OPEN,
    )
    count = session.exec(select(func.count()).select_from(query.subquery())).one()
    rows = session.exec(
        query.order_by(col(PendingQuestion.created_at).desc(), col(PendingQuestion.id))
        .offset(skip)
        .limit(limit)
    ).all()
    return QuestionsList(
        data=[QuestionPublic.model_validate(row) for row in rows], count=count
    )


def read_question(
    principal: Principal, session: Session, question_id: UUID
) -> QuestionPublic:
    return QuestionPublic.model_validate(_question(principal, session, question_id))


def _question(
    principal: Principal, session: Session, question_id: UUID
) -> PendingQuestion:
    from app.domains.change_request.employee import EmployeeRecordNotFound, employee_id

    question = session.exec(
        select(PendingQuestion)
        .where(
            PendingQuestion.org_id == principal.org_id,
            PendingQuestion.target_employee_id == employee_id(principal),
            PendingQuestion.id == question_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if question is None:
        raise EmployeeRecordNotFound()
    return question


def answer_question(
    principal: Principal, session: Session, question_id: UUID, answer: str
) -> QuestionPublic:
    from app.domains.change_request.employee import RequestConflict

    answer = AnswerInput(answer=answer).answer.strip()
    question = _question(principal, session, question_id)
    if question.status != QuestionStatus.OPEN:
        raise RequestConflict("问题已回答或已关闭")
    now = utc_now()
    evidence, _ = append_evidence(
        session,
        org_id=principal.org_id,
        subject_employee_id=question.target_employee_id,
        kind=EvidenceKind.SELF_REPORT,
        source="self_report:question",
        source_ref=str(question.id),
        title="员工补充回答",
        content={"question": question.question, "text": answer},
        visibility=Visibility.RESTRICTED,
        provenance={"question_id": str(question.id), "user_id": str(principal.user_id)},
        occurred_at=now,
    )
    question.answer_evidence_id = evidence.id
    question.status = QuestionStatus.ANSWERED
    question.answered_at = now
    session.exec(
        update(InboxItem)
        .where(
            col(InboxItem.org_id) == principal.org_id,
            col(InboxItem.recipient_employee_id) == question.target_employee_id,
            col(InboxItem.question_id) == question.id,
        )
        .values(done_at=now, read_at=func.coalesce(InboxItem.read_at, now))
    )
    record_audit(
        session,
        org_id=principal.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="question.answered",
        target_type="pending_question",
        target_id=str(question.id),
        details={"evidence_id": str(evidence.id)},
    )
    session.flush()
    return QuestionPublic.model_validate(question)
