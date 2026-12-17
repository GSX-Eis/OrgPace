"""Capacity approval detail provider registered with the inbox domain."""

from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import select as select_columns
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.authz.policies import can_view_employee
from app.authz.principal import Principal
from app.domains.audit.models import AuditEvent
from app.domains.capacity.common import (
    record_capacity_inbox_link as record_capacity_inbox_link,
)
from app.domains.capacity.common import (
    user_names,
)
from app.domains.capacity.models import (
    CapacityInboxLink,
    CapacityRequestStatus,
    CapacityWeek,
    CapacityWorkloadRequest,
)
from app.domains.inbox.models import InboxItem
from app.domains.inbox.schemas import InboxWorkloadRequestDetail
from app.domains.inbox.service import register_capacity_provider
from app.domains.org.models import Employee
from app.domains.review.routing import can_review


class CapacityInboxProvider:
    def fetch_rows(
        self,
        session: Session,
        scope: ColumnElement[bool],
        matches: ColumnElement[bool],
        skip: int,
        limit: int,
    ) -> list[tuple[InboxItem, UUID | None]]:
        rows = session.exec(
            select(InboxItem, CapacityInboxLink)
            .outerjoin(
                CapacityInboxLink,
                (col(CapacityInboxLink.org_id) == InboxItem.org_id)
                & (col(CapacityInboxLink.inbox_item_id) == InboxItem.id),
            )
            .where(scope, matches)
            .order_by(col(InboxItem.created_at).desc(), col(InboxItem.id))
            .offset(skip)
            .limit(limit)
        ).all()
        return [
            (item, link.workload_request_id if link else None) for item, link in rows
        ]

    def fetch_one(
        self, session: Session, scope: ColumnElement[bool], inbox_id: UUID
    ) -> tuple[InboxItem, UUID | None] | None:
        found = session.exec(
            select(InboxItem, CapacityInboxLink)
            .outerjoin(
                CapacityInboxLink,
                (col(CapacityInboxLink.org_id) == InboxItem.org_id)
                & (col(CapacityInboxLink.inbox_item_id) == InboxItem.id),
            )
            .where(scope, InboxItem.id == inbox_id)
        ).one_or_none()
        if found is None:
            return None
        item, link = found
        return (item, link.workload_request_id if link else None)

    def link_for(
        self, session: Session, org_id: UUID, inbox_item_id: UUID
    ) -> UUID | None:
        link = session.exec(
            select(CapacityInboxLink).where(
                CapacityInboxLink.org_id == org_id,
                CapacityInboxLink.inbox_item_id == inbox_item_id,
            )
        ).one_or_none()
        return link.workload_request_id if link else None

    def pending_workload(self) -> ColumnElement[bool]:
        link, req = aliased(CapacityInboxLink), aliased(CapacityWorkloadRequest)
        return col(InboxItem.id).in_(
            select_columns(col(link.inbox_item_id))
            .join(
                req,
                (col(req.org_id) == col(link.org_id))
                & (col(req.id) == col(link.workload_request_id)),
            )
            .where(col(req.status) == CapacityRequestStatus.PENDING)
        )

    def workload_detail(
        self, principal: Principal, session: Session, workload_request_id: UUID
    ) -> InboxWorkloadRequestDetail | None:
        row = session.exec(
            select(CapacityWorkloadRequest).where(
                CapacityWorkloadRequest.org_id == principal.org_id,
                CapacityWorkloadRequest.id == workload_request_id,
            )
        ).one_or_none()
        if row is None:
            return None
        subject = session.exec(
            select(Employee).where(
                Employee.org_id == principal.org_id,
                Employee.id == row.employee_id,
            )
        ).one_or_none()
        if subject is None or not can_view_employee(principal, subject):
            return None
        if not (
            principal.employee_id == row.employee_id
            or can_review(session, principal, row.employee_id) is not None
            or row.decided_by_user_id == principal.user_id
            or row.decided_for_user_id == principal.user_id
        ):
            return None

        before_percent: int | None = None
        event = session.exec(
            select(AuditEvent)
            .where(
                AuditEvent.org_id == principal.org_id,
                AuditEvent.target_type == "capacity_workload_request",
                AuditEvent.target_id == str(row.id),
                col(AuditEvent.action).in_(
                    [
                        "capacity.workload_request_approved",
                        "capacity.workload_request_returned",
                    ]
                ),
            )
            .order_by(col(AuditEvent.created_at).desc(), col(AuditEvent.id))
        ).first()
        if event is not None and isinstance(event.details, dict):
            raw_before = event.details.get("before_percent")
            if isinstance(raw_before, int):
                before_percent = raw_before
        if (
            before_percent is None
            and row.status != CapacityRequestStatus.APPROVED
            and row.start_week is not None
        ):
            before_percent = session.exec(
                select(CapacityWeek.other_percent).where(
                    CapacityWeek.org_id == principal.org_id,
                    CapacityWeek.employee_id == row.employee_id,
                    CapacityWeek.week_start == row.start_week,
                )
            ).one_or_none()

        reviewer_name = (
            user_names(session, principal.org_id, {row.decided_by_user_id}).get(
                row.decided_by_user_id
            )
            if row.decided_by_user_id is not None
            else None
        )
        return InboxWorkloadRequestDetail(
            request_id=row.id,
            status=row.status.value,
            before_percent=before_percent,
            requested_percent=row.requested_percent,
            start_week=row.start_week,
            end_week=row.end_week,
            reason=row.reason,
            decision_note=row.decision_note,
            decided_at=row.decided_at,
            reviewer_name=reviewer_name,
        )


register_capacity_provider(CapacityInboxProvider())
