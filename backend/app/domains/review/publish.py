from collections.abc import Collection
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.rollback import register_policy_restorer
from app.domains.base import utc_now
from app.domains.capability.models import CapabilityDefinition
from app.domains.capability.service import get_schema, list_capabilities
from app.domains.change_request.claim import ClaimAfter
from app.domains.change_request.employee import RequestConflict
from app.domains.change_request.models import (
    ChangeItem,
    ChangeItemEvidence,
    ChangeOp,
    ProfileChangeRequest,
    RequestOrigin,
    ReviewDecision,
    ReviewVia,
)
from app.domains.evidence.models import Evidence
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.inbox.service import add_item
from app.domains.org.models import Employee
from app.domains.profile.models import (
    AssessmentStatus,
    ClaimEvidence,
    EvidenceRelation,
    ProfileClaim,
    ProfileVersion,
)
from app.domains.profile.service import build_profile_snapshot
from app.i18n import bilingual


def current_claims_by_subject(
    session: Session, org_id: UUID, employee_ids: Collection[UUID]
) -> dict[UUID, dict[str, ProfileClaim]]:
    rows = session.exec(
        select(ProfileClaim, CapabilityDefinition.key)
        .join(
            CapabilityDefinition,
            (col(CapabilityDefinition.id) == ProfileClaim.capability_definition_id)
            & (col(CapabilityDefinition.org_id) == ProfileClaim.org_id),
        )
        .where(
            ProfileClaim.org_id == org_id,
            col(ProfileClaim.subject_employee_id).in_(employee_ids),
        )
        .order_by(col(ProfileClaim.created_at), col(ProfileClaim.id))
    ).all()
    superseded = {c.supersedes_claim_id for c, _ in rows}
    result: dict[UUID, dict[str, ProfileClaim]] = {e: {} for e in employee_ids}
    for claim, key in rows:
        if claim.id not in superseded:
            result[claim.subject_employee_id][key] = claim
    return result


def current_claims(
    session: Session, org_id: UUID, employee_id: UUID
) -> dict[str, ProfileClaim]:
    return current_claims_by_subject(session, org_id, [employee_id])[employee_id]


def item_evidence(
    session: Session, item: ChangeItem
) -> dict[UUID, tuple[Evidence, EvidenceRelation]]:
    return {
        e.id: (e, link.relation)
        for link, e in session.exec(
            select(ChangeItemEvidence, Evidence)
            .join(
                Evidence,
                (col(Evidence.id) == ChangeItemEvidence.evidence_id)
                & (col(Evidence.org_id) == ChangeItemEvidence.org_id),
            )
            .where(
                ChangeItemEvidence.org_id == item.org_id,
                ChangeItemEvidence.item_id == item.id,
            )
        ).all()
    }


def effective_evidence(
    session: Session,
    item: ChangeItem,
    target: ProfileClaim | None,
    evidence: dict[UUID, tuple[Evidence, EvidenceRelation]],
) -> dict[UUID, tuple[Evidence, EvidenceRelation]]:
    if item.op == ChangeOp.RETRACT:
        return {}
    result = evidence.copy()
    if item.op == ChangeOp.ATTACH_EVIDENCE and target is not None:
        for link, e in session.exec(
            select(ClaimEvidence, Evidence)
            .join(
                Evidence,
                (col(Evidence.id) == ClaimEvidence.evidence_id)
                & (col(Evidence.org_id) == ClaimEvidence.org_id),
            )
            .where(
                ClaimEvidence.org_id == item.org_id,
                ClaimEvidence.claim_id == target.id,
            )
        ).all():
            result.setdefault(e.id, (e, link.relation))
    return result


def jira_only(evidence: dict[UUID, tuple[Evidence, EvidenceRelation]]) -> bool:
    supports = [
        e for e, relation in evidence.values() if relation == EvidenceRelation.SUPPORTS
    ]
    return bool(supports) and all(e.source == "jira" for e in supports)


def publish(
    session: Session,
    request: ProfileChangeRequest,
    items: list[ChangeItem],
    decision: ReviewDecision,
    *,
    confirmed_override: bool = False,
) -> ProfileVersion:
    org_id, subject = request.org_id, request.subject_employee_id
    schema = get_schema(session, org_id)
    definitions = {c.key: c for c in list_capabilities(session, org_id, schema.id)}
    current = current_claims(session, org_id, subject)
    publisher: dict[str, JsonValue] = {
        "actor_type": "user" if decision.reviewer_user_id else "system_worker",
        "user_id": str(decision.reviewer_user_id)
        if decision.reviewer_user_id
        else None,
        "via": decision.via.value,
        "request_id": str(request.id),
        "decision_id": str(decision.id),
    }
    for item in items:
        explanation = item.explanation
        original = session.exec(
            select(CapabilityDefinition).where(
                CapabilityDefinition.org_id == org_id,
                CapabilityDefinition.id == item.capability_definition_id,
            )
        ).one()
        target = current.get(original.key)
        evidence = effective_evidence(
            session, item, target, item_evidence(session, item)
        )
        if item.op in (ChangeOp.ATTACH_EVIDENCE, ChangeOp.RETRACT) and target is None:
            raise RequestConflict("目标判断不存在，请重新查看")
        if (target.id if target else None) != item.target_claim_id:
            raise RequestConflict("目标判断已被其他请求取代，请重新查看")
        if item.op == ChangeOp.ATTACH_EVIDENCE and target is not None:
            if (
                decision.via == ReviewVia.SYNC
                or request.origin == RequestOrigin.ASSIGNMENT_FEEDBACK
                or confirmed_override
            ):
                explanation = target.explanation
            after = ClaimAfter.model_validate(
                target.model_dump(
                    include={"statement", "level", "assessment_status", "confidence"}
                )
            )
        elif item.op == ChangeOp.RETRACT and target is not None:
            after = ClaimAfter(
                statement=target.statement, assessment_status=AssessmentStatus.UNKNOWN
            )
        else:
            after = ClaimAfter.model_validate(item.after)
            after.assessment_status = AssessmentStatus.CONFIRMED
        if not confirmed_override and (
            jira_only(evidence)
            or (decision.via == ReviewVia.POLICY and item.op != ChangeOp.RETRACT)
        ):
            after.assessment_status = AssessmentStatus.TENTATIVE
        claim = ProfileClaim(
            org_id=org_id,
            subject_employee_id=subject,
            capability_definition_id=definitions[original.key].id,
            **after.model_dump(
                include={"statement", "level", "assessment_status", "confidence"}
            ),
            explanation=explanation,
            generated_by=publisher,
            supersedes_claim_id=item.target_claim_id,
        )
        session.add(claim)
        session.flush()
        session.add_all(
            [
                ClaimEvidence(
                    org_id=org_id, claim_id=claim.id, evidence_id=id_, relation=relation
                )
                for id_, (_, relation) in evidence.items()
            ]
        )
        item.published_claim_id = claim.id
        current[original.key] = claim
    session.flush()
    return _append_version(session, org_id, subject, schema.id, publisher, current)


def _append_version(
    session: Session,
    org_id: UUID,
    subject: UUID,
    schema_id: UUID,
    publisher: dict[str, JsonValue],
    current: dict[str, ProfileClaim],
) -> ProfileVersion:
    previous = session.exec(
        select(ProfileVersion)
        .where(
            ProfileVersion.org_id == org_id,
            ProfileVersion.subject_employee_id == subject,
        )
        .order_by(col(ProfileVersion.revision).desc())
    ).first()
    version = ProfileVersion(
        org_id=org_id,
        subject_employee_id=subject,
        revision=previous.revision + 1 if previous else 1,
        schema_version_id=schema_id,
        published_at=utc_now(),
        published_by=publisher,
        supersedes_version_id=previous.id if previous else None,
        snapshot=build_profile_snapshot(
            session,
            org_id=org_id,
            employee_id=subject,
            claim_ids=[c.id for c in current.values()],
        ),
    )
    session.add(version)
    session.flush()
    return version


def _restore_decision(
    session: Session, principal: Principal, details: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """Append superseding claims and a new version; published rows are never edited."""
    org_id = principal.org_id
    entries = details.get("restorable_claims")
    if not details.get("published_version_id") or not isinstance(entries, list):
        raise HTTPException(422, "该事件不支持撤回")
    subject = UUID(str(details["subject_employee_id"]))
    if principal.employee_id == subject:
        raise HTTPException(403, "不能撤回本人画像的审批，请由其他管理员处理")
    session.exec(
        select(Employee.id)
        .where(Employee.org_id == org_id, Employee.id == subject)
        .with_for_update()
    ).one()
    latest = session.exec(
        select(ProfileVersion)
        .where(
            ProfileVersion.org_id == org_id,
            ProfileVersion.subject_employee_id == subject,
        )
        .order_by(col(ProfileVersion.revision).desc())
    ).first()
    if latest is None or str(latest.id) != details["published_version_id"]:
        raise HTTPException(409, "该员工画像已有更新版本，无法撤回")
    current = current_claims(session, org_id, subject)
    publisher: dict[str, JsonValue] = {
        "actor_type": "user",
        "user_id": str(principal.user_id),
        "via": "rollback",
    }
    for entry in entries:
        assert isinstance(entry, dict)
        published = current.get(str(entry["capability_key"]))
        if published is None or str(published.id) != entry["published_claim_id"]:
            raise HTTPException(409, "该员工画像已有更新版本，无法撤回")
        target = (
            session.get(ProfileClaim, UUID(str(entry["target_claim_id"])))
            if entry["target_claim_id"]
            else None
        )
        data = (
            target.model_dump(exclude={"id", "created_at"})
            if target
            else {
                "statement": published.statement,
                "assessment_status": AssessmentStatus.UNKNOWN,
            }
        )
        restored = ProfileClaim(
            **{
                **data,
                "org_id": org_id,
                "subject_employee_id": subject,
                "capability_definition_id": published.capability_definition_id,
                "generated_by": publisher,
                "supersedes_claim_id": published.id,
            }
        )
        session.add(restored)
        session.flush()
        if target is not None:
            session.add_all(
                ClaimEvidence(
                    org_id=org_id,
                    claim_id=restored.id,
                    evidence_id=link.evidence_id,
                    relation=link.relation,
                )
                for link in session.exec(
                    select(ClaimEvidence).where(
                        ClaimEvidence.org_id == org_id,
                        ClaimEvidence.claim_id == target.id,
                    )
                ).all()
            )
        current[str(entry["capability_key"])] = restored
    version = _append_version(
        session, org_id, subject, get_schema(session, org_id).id, publisher, current
    )
    zh, en = bilingual(
        "管理员撤回了一次画像审批，你的画像已恢复到审批前的判断，请在画像页查看"
    )
    add_item(
        session,
        InboxItem(
            org_id=org_id,
            recipient_employee_id=subject,
            kind=InboxKind.PROFILE_EDITED,
            message=zh,
            message_en=en,
        ),
    )
    return (
        {"version_id": str(latest.id), "revision": latest.revision},
        {"version_id": str(version.id), "revision": version.revision},
    )


register_policy_restorer("change_request.decided", _restore_decision, uses_details=True)
