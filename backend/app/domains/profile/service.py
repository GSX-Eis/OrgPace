from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, func, select

from app.authz.policies import can_view_evidence_content
from app.authz.principal import Principal
from app.domains.audit.service import record_audit
from app.domains.base import months_before, utc_now
from app.domains.capability.department import department_assignments
from app.domains.capability.models import (
    CapabilityDefinition,
    CapabilitySchemaVersion,
    DepartmentCapability,
    SchemaStatus,
)
from app.domains.capability.schemas import CapabilityPublic, SchemaVersionPublic
from app.domains.capability.service import (
    level_exists,
    list_capabilities,
)
from app.domains.drafting.models import UpdateSetting
from app.domains.evidence.models import Evidence, EvidenceStatus, Visibility
from app.domains.evidence.service import evidence_access, restricted_title
from app.domains.org.models import Employee, OrgMembership
from app.domains.org.service import (
    employee_summary,
    visible_employee,
    visible_employee_or_scoped,
)
from app.domains.profile.models import (
    AssessmentStatus,
    ClaimEvidence,
    ProfileClaim,
    ProfileVersion,
)
from app.domains.profile.schemas import (
    ClaimEvidencePublic,
    PendingProfileChange,
    ProfileCapabilityReview,
    ProfileCounts,
    ProfileItem,
    ProfileVersionsPublic,
    ProfileVersionSummary,
    ProfileVersionView,
    ProfileView,
    PublisherPublic,
    SnapshotClaim,
)
from app.models import User


class VersionNotFound(HTTPException):
    def __init__(self) -> None:
        super().__init__(404, "画像版本不存在")


DEFAULT_STALE_AFTER_MONTHS = 24


def profile_items(
    session: Session,
    principal: Principal,
    schema_id: UUID,
    claims: list[SnapshotClaim],
    disputed_keys: set[str] | None = None,
    stale_after_months: int | None = None,
    disputed_definitions: list[CapabilityDefinition] | None = None,
) -> tuple[list[ProfileItem], ProfileCounts]:
    capabilities = list_capabilities(session, principal.org_id, schema_id)
    access = evidence_access(
        session,
        principal,
        {ref.evidence_id for claim in claims for ref in claim.evidence},
    )
    for snapshot in claims:
        for ref in snapshot.evidence:
            record = access.get(ref.evidence_id)
            ref.redacted = record is None or not record[1]
            ref.occurred_at = record[0].occurred_at if record else None
            if ref.redacted:
                ref.title = restricted_title(ref.kind)
    originals = {c.id: c for c in capabilities}
    missing_ids = {c.capability_definition_id for c in claims} - originals.keys()
    if missing_ids:
        originals.update(
            (c.id, c)
            for c in session.exec(
                select(CapabilityDefinition).where(
                    CapabilityDefinition.org_id == principal.org_id,
                    col(CapabilityDefinition.id).in_(missing_ids),
                )
            ).all()
        )
    by_key = {
        originals[c.capability_definition_id].key: c
        for c in claims
        if c.capability_definition_id in originals
    }
    active_keys = {c.key for c in capabilities}
    removed = [
        originals[c.capability_definition_id]
        for k, c in by_key.items()
        if k not in active_keys
    ]
    seen_disputed = active_keys | by_key.keys()
    for cap in disputed_definitions or []:
        if cap.key not in seen_disputed:
            seen_disputed.add(cap.key)
            removed.append(cap)
    months = stale_after_months
    if months is None:
        months = session.exec(
            select(UpdateSetting.stale_after_months).where(
                UpdateSetting.org_id == principal.org_id
            )
        ).one_or_none()
        if months is None:
            months = DEFAULT_STALE_AFTER_MONTHS
    cutoff = months_before(utc_now(), months)
    items = []
    for capability in [*capabilities, *removed]:
        claim = by_key.get(capability.key)
        adjusted = bool(
            claim and not level_exists(capability.level_rubric, claim.level)
        )
        old_description = None
        if claim and adjusted:
            rubric = originals[claim.capability_definition_id].level_rubric or {}
            levels = rubric.get("levels", [])
            if isinstance(levels, list):
                old_description = next(
                    (
                        str(v.get("description") or v.get("label") or claim.level)
                        for v in levels
                        if isinstance(v, dict) and v.get("key") == claim.level
                    ),
                    claim.level,
                )
        dates = (
            [
                access[ref.evidence_id][0].occurred_at
                for ref in claim.evidence
                if ref.evidence_id in access
                and access[ref.evidence_id][0].status == EvidenceStatus.ACTIVE
                and access[ref.evidence_id][0].occurred_at is not None
            ]
            if claim
            else []
        )
        latest = max((date for date in dates if date is not None), default=None)
        items.append(
            ProfileItem(
                capability=CapabilityPublic.model_validate(capability),
                claim=claim,
                status=AssessmentStatus.DISPUTED
                if disputed_keys and capability.key in disputed_keys
                else claim.assessment_status
                if claim
                else AssessmentStatus.UNKNOWN,
                evidence_stale=bool(
                    claim
                    and claim.assessment_status == AssessmentStatus.CONFIRMED
                    and latest
                    and latest < cutoff
                ),
                retired=capability.key not in active_keys,
                level_adjusted=adjusted,
                original_level_description=old_description,
            )
        )
    return items, ProfileCounts(
        **{
            status.value: sum(item.status == status for item in items)
            for status in AssessmentStatus
        }
    )


def _utc(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt and dt.tzinfo is None else dt


def _attach_candidate_states(
    session: Session, org_id: UUID, employee_id: UUID, items: list[ProfileItem]
) -> None:
    from app.domains.change_request.models import (
        ChangeItem,
        ItemDecision,
        ProfileChangeRequest,
        RequestStatus,
    )

    rows = session.exec(
        select(ChangeItem, ProfileChangeRequest, CapabilityDefinition.key)
        .join(
            ProfileChangeRequest,
            (col(ProfileChangeRequest.id) == ChangeItem.request_id)
            & (col(ProfileChangeRequest.org_id) == ChangeItem.org_id),
        )
        .join(
            CapabilityDefinition,
            (col(CapabilityDefinition.id) == ChangeItem.capability_definition_id)
            & (col(CapabilityDefinition.org_id) == ChangeItem.org_id),
        )
        .where(
            ProfileChangeRequest.org_id == org_id,
            ProfileChangeRequest.subject_employee_id == employee_id,
            col(ProfileChangeRequest.status).notin_(
                [
                    RequestStatus.DRAFT,
                    RequestStatus.PENDING_OWNER,
                    RequestStatus.WITHDRAWN,
                ]
            ),
        )
    ).all()
    if not rows:
        return
    latest_pending: dict[
        str, tuple[datetime, UUID, ChangeItem, ProfileChangeRequest]
    ] = {}
    latest_decided: dict[
        str, tuple[datetime, UUID, ChangeItem, ProfileChangeRequest]
    ] = {}
    for change_item, request, key in rows:
        if (
            request.status == RequestStatus.PENDING_REVIEW
            and change_item.decision is None
        ):
            ts = _utc(request.submitted_at or request.created_at)
            assert ts is not None
            current = latest_pending.get(key)
            if current is None or (ts, change_item.id) > (current[0], current[1]):
                latest_pending[key] = (ts, change_item.id, change_item, request)
        elif change_item.decision is not None:
            ts = _utc(request.decided_at or request.updated_at)
            assert ts is not None
            current = latest_decided.get(key)
            if current is None or (ts, change_item.id) > (current[0], current[1]):
                latest_decided[key] = (ts, change_item.id, change_item, request)
    for item in items:
        key = item.capability.key
        pending = latest_pending.get(key)
        if pending is not None:
            _, _, change_item, request = pending
            after = change_item.after if isinstance(change_item.after, dict) else None
            item.pending_change = PendingProfileChange(
                request_id=request.id,
                op=change_item.op,
                statement=str(after["statement"])
                if after and isinstance(after.get("statement"), str)
                else None,
                level=str(after["level"])
                if after and isinstance(after.get("level"), str)
                else None,
                submitted_at=request.submitted_at,
            )
        decided = latest_decided.get(key)
        if decided is None:
            continue
        decided_ts, _, change_item, request = decided
        if change_item.decision not in (
            ItemDecision.CHANGES_REQUESTED,
            ItemDecision.REJECTED,
        ):
            continue
        if pending is not None and pending[0] >= decided_ts:
            continue
        claim_ts = _utc(item.claim.created_at) if item.claim else None
        if claim_ts is not None and claim_ts > decided_ts:
            continue
        item.latest_review = ProfileCapabilityReview(
            request_id=request.id,
            decision="changes_requested"
            if change_item.decision == ItemDecision.CHANGES_REQUESTED
            else "rejected",
            reason=change_item.decision_reason,
            decided_at=request.decided_at or request.updated_at,
        )


def read_profile(
    session: Session,
    principal: Principal,
    employee_id: UUID,
    *,
    via: str | None = None,
) -> ProfileView:
    """Read a profile; with ``via`` set, audit an org admin's cross-department view."""
    employee_row = visible_employee_or_scoped(session, principal, employee_id)
    cross_department = (
        via is not None
        and principal.is_org_admin
        and principal.user_id is not None
        and principal.employee_id != employee_row.id
        and (
            employee_row.department_id is None
            or employee_row.department_id not in principal.managed_department_ids
        )
    )
    view = _profile_view(session, principal, employee_row)
    if cross_department:
        # Details carry no names, search terms, or profile text (0 PII).
        record_audit(
            session,
            org_id=principal.org_id,
            actor_type=principal.actor_type,
            actor_id=str(principal.user_id),
            action="profile.cross_department_viewed",
            target_type="employee",
            target_id=str(employee_row.id),
            details={"viewer_role": "org_admin", "via": via},
        )
        session.commit()
    return view


def _profile_view(
    session: Session, principal: Principal, employee_row: Employee
) -> ProfileView:
    employee_id = employee_row.id
    employee = employee_summary(session, employee_row, principal)
    department_keys = (
        department_assignments(
            principal.org_id,
            employee.department.id if employee.department else None,
        )
        .with_only_columns(func.array_agg(DepartmentCapability.capability_key))
        .scalar_subquery()
    )
    stale_months = (
        select(UpdateSetting.stale_after_months)
        .where(UpdateSetting.org_id == principal.org_id)
        .scalar_subquery()
    )
    # Read mapping, dictionary and stale threshold together to keep the query bound.
    schema, configured_keys, configured_months = session.exec(
        select(CapabilitySchemaVersion, department_keys, stale_months)
        .select_from(Employee)
        .outerjoin(
            CapabilitySchemaVersion,
            (col(CapabilitySchemaVersion.org_id) == Employee.org_id)
            & (col(CapabilitySchemaVersion.status) == SchemaStatus.ACTIVE),
        )
        .where(Employee.org_id == principal.org_id, Employee.id == employee_id)
    ).one()
    keys = set(configured_keys or [])
    if schema is None:
        return ProfileView(
            employee=employee,
            schema_version=None,
            latest_published=employee.latest_published,
            items=[],
            counts=ProfileCounts(),
            department_capabilities_configured=bool(keys),
        )
    from app.domains.change_request.models import ChangeItem
    from app.domains.review.models import AppealStatus, ReviewAppeal

    disputes = (
        select(func.array_agg(CapabilityDefinition.key))
        .select_from(ReviewAppeal)
        .join(
            ChangeItem,
            (col(ChangeItem.id) == ReviewAppeal.item_id)
            & (col(ChangeItem.org_id) == ReviewAppeal.org_id),
        )
        .join(
            CapabilityDefinition,
            (col(CapabilityDefinition.id) == ChangeItem.capability_definition_id)
            & (col(CapabilityDefinition.org_id) == ChangeItem.org_id),
        )
        .where(
            ReviewAppeal.org_id == principal.org_id,
            ReviewAppeal.employee_id == employee_id,
            ReviewAppeal.status == AppealStatus.OPEN,
        )
        .scalar_subquery()
    )
    # Anchor on the employee so appeals also display before any claim is published.
    records = session.exec(
        select(ProfileClaim, disputes)
        .select_from(Employee)
        .outerjoin(
            ProfileClaim,
            (col(ProfileClaim.org_id) == Employee.org_id)
            & (col(ProfileClaim.subject_employee_id) == Employee.id),
        )
        .where(Employee.org_id == principal.org_id, Employee.id == employee_id)
        .order_by(col(ProfileClaim.created_at), col(ProfileClaim.id))
    ).all()
    rows = [claim for claim, _ in records if claim is not None]
    disputed_keys = set(records[0][1] or []) if records else set()
    superseded = {c.supersedes_claim_id for c in rows}
    current = {
        c.id: SnapshotClaim.model_validate(c) for c in rows if c.id not in superseded
    }
    by_id = {claim.id: claim for claim in current.values()}
    for link, evidence in session.exec(
        select(ClaimEvidence, Evidence)
        .join(
            Evidence,
            (col(Evidence.id) == ClaimEvidence.evidence_id)
            & (col(Evidence.org_id) == ClaimEvidence.org_id),
        )
        .where(
            ClaimEvidence.org_id == principal.org_id,
            col(ClaimEvidence.claim_id).in_(by_id),
        )
        .order_by(col(Evidence.id))
    ).all():
        by_id[link.claim_id].evidence.append(
            ClaimEvidencePublic(
                evidence_id=evidence.id,
                kind=evidence.kind,
                status=evidence.status,
                title=evidence.title,
                relation=link.relation,
            )
        )
    disputed_defs = (
        list(
            session.exec(
                select(CapabilityDefinition)
                .join(
                    ChangeItem,
                    (
                        col(ChangeItem.capability_definition_id)
                        == CapabilityDefinition.id
                    )
                    & (col(ChangeItem.org_id) == CapabilityDefinition.org_id),
                )
                .join(
                    ReviewAppeal,
                    (col(ReviewAppeal.item_id) == ChangeItem.id)
                    & (col(ReviewAppeal.org_id) == ChangeItem.org_id),
                )
                .where(
                    ReviewAppeal.org_id == principal.org_id,
                    ReviewAppeal.employee_id == employee_id,
                    ReviewAppeal.status == AppealStatus.OPEN,
                )
                .order_by(
                    col(ReviewAppeal.created_at).desc(), col(ReviewAppeal.id).desc()
                )
            ).all()
        )
        if disputed_keys
        else []
    )
    items, counts = profile_items(
        session,
        principal,
        schema.id,
        list(current.values()),
        disputed_keys,
        configured_months
        if configured_months is not None
        else DEFAULT_STALE_AFTER_MONTHS,
        disputed_definitions=disputed_defs,
    )
    for item in items:
        item.in_department = not item.retired and item.capability.key in keys
    if can_view_evidence_content(
        principal, subject_employee=employee_row, visibility=Visibility.RESTRICTED
    ):
        _attach_candidate_states(session, principal.org_id, employee_id, items)
    return ProfileView(
        employee=employee,
        schema_version=SchemaVersionPublic.model_validate(schema),
        latest_published=employee.latest_published,
        items=items,
        counts=counts,
        department_capabilities_configured=bool(keys),
    )


def version_summaries(
    session: Session, principal: Principal, versions: list[ProfileVersion]
) -> list[ProfileVersionSummary]:
    schemas = {
        s.id: SchemaVersionPublic.model_validate(s)
        for s in session.exec(
            select(CapabilitySchemaVersion).where(
                CapabilitySchemaVersion.org_id == principal.org_id,
                col(CapabilitySchemaVersion.id).in_(
                    {v.schema_version_id for v in versions}
                ),
            )
        ).all()
    }
    user_ids = {
        UUID(str(v.published_by["user_id"]))
        for v in versions
        if v.published_by.get("actor_type") == "user" and v.published_by.get("user_id")
    }
    names = {
        user.id: employee_name or user.full_name or user.username
        for user, employee_name in session.exec(
            select(User, Employee.display_name)
            .outerjoin(
                OrgMembership,
                (col(OrgMembership.user_id) == User.id)
                & (col(OrgMembership.org_id) == principal.org_id),
            )
            .outerjoin(
                Employee,
                (col(Employee.id) == OrgMembership.employee_id)
                & (col(Employee.org_id) == principal.org_id),
            )
            .where(col(User.id).in_(user_ids))
        ).all()
    }
    return [
        ProfileVersionSummary(
            via=str(v.published_by["via"]) if v.published_by.get("via") else None,
            request_id=UUID(str(v.published_by["request_id"]))
            if v.published_by.get("request_id")
            else None,
            revision=v.revision,
            published_at=v.published_at,
            schema_version=schemas[v.schema_version_id],
            published_by=PublisherPublic(
                actor_type=str(v.published_by["actor_type"]),
                display_name=names.get(UUID(str(v.published_by["user_id"])))
                if v.published_by.get("user_id")
                else None,
            ),
        )
        for v in versions
    ]


def list_versions(
    session: Session, principal: Principal, employee_id: UUID
) -> ProfileVersionsPublic:
    visible_employee(session, principal, employee_id)
    versions = list(
        session.exec(
            select(ProfileVersion)
            .where(
                ProfileVersion.org_id == principal.org_id,
                ProfileVersion.subject_employee_id == employee_id,
            )
            .order_by(col(ProfileVersion.revision).desc())
        ).all()
    )
    return ProfileVersionsPublic(
        data=version_summaries(session, principal, versions), count=len(versions)
    )


def read_version(
    session: Session, principal: Principal, employee_id: UUID, revision: int
) -> ProfileVersionView:
    visible_employee(session, principal, employee_id)
    version = session.exec(
        select(ProfileVersion).where(
            ProfileVersion.org_id == principal.org_id,
            ProfileVersion.subject_employee_id == employee_id,
            ProfileVersion.revision == revision,
        )
    ).first()
    if version is None:
        raise VersionNotFound()
    raw_claims = version.snapshot.get("claims", [])
    claims = (
        [SnapshotClaim.model_validate(c) for c in raw_claims]
        if isinstance(raw_claims, list)
        else []
    )
    items, counts = profile_items(session, principal, version.schema_version_id, claims)
    return ProfileVersionView(
        **version_summaries(session, principal, [version])[0].model_dump(),
        items=items,
        counts=counts,
    )


class SnapshotError(ValueError):
    """A requested claim does not belong to this employee and tenant."""


def build_profile_snapshot(
    session: Session, *, org_id: UUID, employee_id: UUID, claim_ids: list[UUID]
) -> dict[str, JsonValue]:
    claims: list[JsonValue] = []
    for claim_id in claim_ids:
        claim = session.exec(
            select(ProfileClaim).where(
                ProfileClaim.org_id == org_id,
                ProfileClaim.subject_employee_id == employee_id,
                ProfileClaim.id == claim_id,
            )
        ).one_or_none()
        if claim is None:
            raise SnapshotError(f"Claim {claim_id} is outside the requested employee")
        row = claim.model_dump(
            mode="json",
            include={
                "id",
                "capability_definition_id",
                "statement",
                "level",
                "assessment_status",
                "confidence",
                "explanation",
                "generated_by",
                "supersedes_claim_id",
            },
        )
        row["evidence"] = [
            {
                "id": str(evidence.id),
                "kind": evidence.kind.value,
                "title": evidence.title,
                "relation": link.relation.value,
            }
            for link, evidence in session.exec(
                select(ClaimEvidence, Evidence)
                .join(
                    Evidence,
                    (col(Evidence.id) == ClaimEvidence.evidence_id)
                    & (col(Evidence.org_id) == ClaimEvidence.org_id),
                )
                .where(
                    ClaimEvidence.org_id == org_id, ClaimEvidence.claim_id == claim_id
                )
                .order_by(col(Evidence.id))
            )
        ]
        claims.append(row)
    return {"claims": claims}
