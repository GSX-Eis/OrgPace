from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from uuid import UUID

from sqlmodel import Session, col, func, select

from app.authz.deps import get_org_principal
from app.authz.policies import employee_scope_clause
from app.authz.principal import Principal
from app.domains.base import utc_now
from app.domains.capacity import calendar
from app.domains.capacity.common import (
    CapacityForbidden,
    CapacityNotFound,
    employee,
    open_jira_task_counts,
    require_enabled,
    user_names,
)
from app.domains.capacity.models import (
    CapacityRequestStatus,
    CapacityUnavailability,
    CapacityWeek,
    CapacityWorkloadRequest,
)
from app.domains.capacity.schemas import (
    LastConfirmed,
    MyWorkload,
    WorkloadList,
    WorkloadPublic,
    WorkloadRequestPublic,
    WorkloadUnavailabilitySegment,
)
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    OrgMembership,
)
from app.domains.review.routing import can_review, review_participants
from app.models import User

AVAILABLE_BELOW = 80


@dataclass
class WorkloadSegments:
    unavailabilities: list[WorkloadUnavailabilitySegment] = field(default_factory=list)


def workload_segments(
    session: Session,
    principal: Principal,
    employees_by_id: dict[UUID, Employee],
    start: date,
    end: date,
) -> dict[UUID, WorkloadSegments]:
    ids = list(employees_by_id)
    if not ids:
        return {}
    org_id = principal.org_id
    segments: dict[UUID, WorkloadSegments] = defaultdict(WorkloadSegments)
    for interval in session.exec(
        select(CapacityUnavailability)
        .where(
            CapacityUnavailability.org_id == org_id,
            col(CapacityUnavailability.employee_id).in_(ids),
            CapacityUnavailability.end_date >= start,
            CapacityUnavailability.start_date < end,
        )
        .order_by(
            col(CapacityUnavailability.start_date), col(CapacityUnavailability.id)
        )
    ):
        segments[interval.employee_id].unavailabilities.append(
            WorkloadUnavailabilitySegment.model_validate(interval, from_attributes=True)
        )
    return segments


def views(
    principal: Principal,
    session: Session,
    employees: list[Employee],
    from_week: date | None = None,
    weeks: int = 8,
    *,
    include_segments: bool = False,
) -> list[WorkloadPublic]:
    ids = [e.id for e in employees]
    org_id = principal.org_id
    current = calendar.this_week(session, org_id)
    start = from_week or current
    weekly = calendar.loads(session, org_id, ids, start, weeks)
    segments = (
        workload_segments(
            session,
            principal,
            {e.id: e for e in employees},
            start,
            start + timedelta(weeks=weeks),
        )
        if include_segments
        else {}
    )
    pending = {
        r.employee_id: r
        for r in session.exec(
            select(CapacityWorkloadRequest).where(
                CapacityWorkloadRequest.org_id == org_id,
                col(CapacityWorkloadRequest.employee_id).in_(ids),
                CapacityWorkloadRequest.status == CapacityRequestStatus.PENDING,
            )
        ).all()
    }
    current_loads = (
        weekly if start == current else calendar.loads(session, org_id, ids, current, 1)
    )
    cutoff = utc_now() - timedelta(days=calendar.FRESH_DAYS)
    latest = {
        record.employee_id: record
        for record in session.exec(
            select(CapacityWeek)
            .where(
                CapacityWeek.org_id == org_id,
                col(CapacityWeek.employee_id).in_(ids),
                CapacityWeek.confirmed_at >= cutoff,
            )
            .distinct(col(CapacityWeek.employee_id))
            .order_by(
                col(CapacityWeek.employee_id), col(CapacityWeek.week_start).desc()
            )
        ).all()
    }
    jira = open_jira_task_counts(session, org_id, ids)
    departments = {
        d.id: d.name
        for d in session.exec(
            select(Department).where(Department.org_id == org_id)
        ).all()
    }
    result = []
    empty_segments = WorkloadSegments()
    for e in employees:
        request = pending.get(e.id)
        load = current_loads[e.id][0]
        base, platform = load.other_percent, load.platform_percent
        last = latest.get(e.id)
        total = None if base is None else base + platform
        intervals = segments.get(e.id, empty_segments)
        result.append(
            WorkloadPublic(
                employee_id=e.id,
                employee_name=e.display_name,
                department_id=e.department_id,
                department_name=departments.get(e.department_id)
                if e.department_id
                else None,
                jira_task_count=jira.get(e.id),
                base_percent=base,
                platform_percent=platform,
                confirmed_percent=total,
                band="unconfirmed"
                if load.status != "confirmed" or total is None
                else "available"
                if total < load.capacity_percent * AVAILABLE_BELOW // 100
                else "overloaded"
                if total > load.capacity_percent
                else "full",
                weeks=weekly[e.id],
                assignments=[],
                holds=[],
                unavailabilities=intervals.unavailabilities,
                correction_pending={
                    w.week_start: request is not None
                    and (request.start_week or current)
                    <= w.week_start
                    <= (request.end_week or current)
                    for w in weekly[e.id]
                },
                last_confirmed=LastConfirmed(
                    percent=last.other_percent,
                    week_start=last.week_start,
                    confirmed_at=last.confirmed_at,
                )
                if last
                else None,
            )
        )
    return result


def workload_reviewers(
    principal: Principal, session: Session, employee_id: UUID
) -> list[User]:
    managers, delegates = review_participants(session, principal.org_id, employee_id)
    recipients = set(managers) | delegates
    if not recipients:
        return []
    users = session.exec(
        select(User)
        .join(OrgMembership, col(OrgMembership.user_id) == User.id)
        .where(
            OrgMembership.org_id == principal.org_id,
            col(User.id).in_(recipients),
            User.is_active,
        )
        .order_by(col(User.id))
    ).all()
    return [
        user
        for user in users
        if user.id != principal.user_id
        and can_review(
            session,
            get_org_principal(principal.org_id, user, session),
            employee_id,
        )
        is not None
    ]


def workload_reviewer_names(
    principal: Principal, session: Session, users: list[User]
) -> list[str]:
    return list(
        user_names(session, principal.org_id, {user.id for user in users}).values()
    )


def get_my_workload(
    principal: Principal,
    session: Session,
    from_week: date | None = None,
    weeks: int = 8,
) -> MyWorkload:
    require_enabled(principal, session)
    subject = employee(principal, session, principal.employee_id)
    requests = session.exec(
        select(CapacityWorkloadRequest)
        .where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            CapacityWorkloadRequest.employee_id == subject.id,
        )
        .order_by(
            col(CapacityWorkloadRequest.created_at).desc(),
            col(CapacityWorkloadRequest.id),
        )
    ).all()
    return MyWorkload(
        **views(principal, session, [subject], from_week, weeks, include_segments=True)[
            0
        ].model_dump(),
        requests=[WorkloadRequestPublic.model_validate(r) for r in requests],
        reviewer_names=workload_reviewer_names(
            principal, session, workload_reviewers(principal, session, subject.id)
        ),
    )


def list_workloads(
    principal: Principal,
    session: Session,
    department_id: UUID | None = None,
    from_week: date | None = None,
    weeks: int = 8,
    *,
    employee_name: str | None = None,
) -> WorkloadList:
    require_enabled(principal, session)
    if not principal.is_org_admin and not principal.managed_department_ids:
        raise CapacityForbidden()
    query = (
        select(Employee)
        .outerjoin(
            Department,
            (col(Department.org_id) == Employee.org_id)
            & (col(Department.id) == Employee.department_id),
        )
        .where(
            employee_scope_clause(principal),
            Employee.employment_status == EmploymentStatus.ACTIVE,
        )
    )
    if department_id is not None:
        if (
            not principal.is_org_admin
            and department_id not in principal.managed_department_ids
        ):
            raise CapacityNotFound()
        query = query.where(Employee.department_id == department_id)
    if employee_name is not None:
        query = query.where(
            func.lower(Employee.display_name) == func.lower(employee_name)
        )
    rows = list(
        session.exec(
            query.order_by(
                col(Department.name), col(Employee.display_name), col(Employee.id)
            )
        ).all()
    )
    data = views(principal, session, rows, from_week, weeks, include_segments=True)
    return WorkloadList(data=data, count=len(data))
