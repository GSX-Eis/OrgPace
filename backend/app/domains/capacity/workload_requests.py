from datetime import date, datetime, timedelta
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, func, or_, select, update

from app.authz.principal import Principal
from app.domains.audit.rollback import register_policy_restorer
from app.domains.base import utc_now
from app.domains.capacity import calendar
from app.domains.capacity import workload_weeks as ww
from app.domains.capacity.common import (
    WORKLOAD_REVIEW_NOTICE as WORKLOAD_REVIEW_NOTICE,
)
from app.domains.capacity.common import (
    CapacityConflict,
    CapacityNotFound,
    audit,
    employee,
    notify_employee,
    record_capacity_inbox_link,
    user_names,
)
from app.domains.capacity.forecast import refresh_org_forecasts
from app.domains.capacity.models import (
    CapacityInboxLink,
    CapacityRequestStatus,
    CapacityWeek,
    CapacityWorkloadRequest,
)
from app.domains.capacity.schemas import (
    Via,
    WorkloadDecisionInput,
    WorkloadRequestInput,
    WorkloadRequestList,
    WorkloadRequestPreview,
    WorkloadRequestPreviewWeek,
    WorkloadRequestPublic,
)
from app.domains.capacity.settings import require_enabled
from app.domains.capacity.workload_views import (
    workload_reviewer_names,
    workload_reviewers,
)
from app.domains.capacity.workload_weeks import set_week
from app.domains.inbox.models import InboxItem, InboxKind, InboxTargetType
from app.domains.inbox.service import add_item
from app.domains.org.models import Employee, EmploymentStatus
from app.domains.review.routing import can_review, reviewable_employees, reviewers_for
from app.i18n import bilingual, tr, use_locale


class WorkloadWeekExpired(HTTPException):
    def __init__(self) -> None:
        super().__init__(422, "结束周不能早于本周")


def validate_request_week(end_week: date, current: date) -> None:
    if end_week < current:
        raise WorkloadWeekExpired()


def request_workload_change(
    principal: Principal,
    session: Session,
    requested_percent: int,
    reason: str,
    start_week: date,
    end_week: date,
    *,
    via: Via = "web",
    client_name: str | None = None,
) -> WorkloadRequestPublic:
    body = WorkloadRequestInput(
        requested_percent=requested_percent,
        reason=reason,
        start_week=start_week,
        end_week=end_week,
    )
    require_enabled(principal, session)
    subject = employee(principal, session, principal.employee_id, lock=True)
    validate_request_week(body.end_week, calendar.this_week(session, principal.org_id))
    pending = session.exec(
        select(CapacityWorkloadRequest.id).where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            CapacityWorkloadRequest.employee_id == subject.id,
            CapacityWorkloadRequest.status == CapacityRequestStatus.PENDING,
        )
    ).first()
    if pending:
        raise CapacityConflict()
    row = CapacityWorkloadRequest(
        org_id=principal.org_id, employee_id=subject.id, **body.model_dump()
    )
    session.add(row)
    session.flush()
    reviewers = workload_reviewers(principal, session, subject.id)
    primary_ids = set(reviewers_for(session, principal.org_id, subject.id))
    for user in reviewers:
        if user.id not in primary_ids:
            continue
        msg_zh, msg_en = bilingual(
            "有负荷调整申请等你审批（周次 {start} 至 {end}）。请前往「待审批 → 负荷调整」处理。",
            start=body.start_week,
            end=body.end_week,
        )
        todo = InboxItem(
            org_id=principal.org_id,
            recipient_user_id=user.id,
            kind=InboxKind.CAPACITY,
            target_type=InboxTargetType.REVIEWS_WORKLOAD,
            message=msg_zh,
            message_en=msg_en,
        )
        add_item(session, todo)
        record_capacity_inbox_link(session, todo, workload_request_id=row.id)
    base = session.exec(
        select(CapacityWeek.other_percent).where(
            CapacityWeek.org_id == principal.org_id,
            CapacityWeek.employee_id == subject.id,
            CapacityWeek.week_start == calendar.this_week(session, principal.org_id),
        )
    ).one_or_none()
    audit(
        principal,
        session,
        "capacity.workload_requested",
        "capacity_workload_request",
        row.id,
        via,
        client_name,
        {"before_percent": base, "after_percent": body.requested_percent},
    )
    result = WorkloadRequestPublic.model_validate(row)
    result.reviewer_names = workload_reviewer_names(principal, session, reviewers)
    return result


def _projections(
    session: Session, oid: UUID, rows: list[CapacityWorkloadRequest]
) -> dict[UUID, tuple[int | None, bool]]:
    """Per request: worst week of requested + platform load, and baseline coverage."""
    if not rows:
        return {}
    this = calendar.this_week(session, oid)
    spans: dict[UUID, tuple[date, int]] = {}
    for r in rows:
        first = r.start_week or this
        last = max(r.end_week or first, first)
        count = (last - first).days // 7 + 1
        # The employee's pending requests are merged into one covering span.
        old_first, old_count = spans.get(r.employee_id, (first, count))
        low = min(first, old_first)
        high = max(
            first + timedelta(weeks=count), old_first + timedelta(weeks=old_count)
        )
        spans[r.employee_id] = (low, (high - low).days // 7)
    loaded = calendar.loads(
        session, oid, list(spans), min(f for f, _ in spans.values()), 1, spans=spans
    )
    by_week = {e: {w.week_start: w for w in weeks} for e, weeks in loaded.items()}
    result: dict[UUID, tuple[int | None, bool]] = {}
    for r in rows:
        first = r.start_week or this
        last = max(r.end_week or first, first)
        wanted = [
            first + timedelta(weeks=i) for i in range((last - first).days // 7 + 1)
        ]
        present = [
            by_week[r.employee_id][d] for d in wanted if d in by_week[r.employee_id]
        ]
        totals = [r.requested_percent + w.platform_percent for w in present]
        result[r.id] = (max(totals, default=None), len(present) == len(wanted))
    return result


def list_workload_requests(
    principal: Principal, session: Session
) -> WorkloadRequestList:
    require_enabled(principal, session)
    query = (
        select(CapacityWorkloadRequest, Employee.display_name)
        .join(
            Employee,
            (col(Employee.org_id) == CapacityWorkloadRequest.org_id)
            & (col(Employee.id) == CapacityWorkloadRequest.employee_id),
        )
        .where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            Employee.employment_status == EmploymentStatus.ACTIVE,
            or_(
                CapacityWorkloadRequest.status == CapacityRequestStatus.PENDING,
                CapacityWorkloadRequest.decided_by_user_id == principal.user_id,
                CapacityWorkloadRequest.decided_for_user_id == principal.user_id,
            ),
        )
        .order_by(
            col(CapacityWorkloadRequest.created_at).desc(),
            col(CapacityWorkloadRequest.id),
        )
    )
    rows = list(
        session.exec(
            query.where(CapacityWorkloadRequest.status == CapacityRequestStatus.PENDING)
        ).all()
    )
    rows.extend(
        session.exec(
            query.where(
                CapacityWorkloadRequest.status != CapacityRequestStatus.PENDING
            ).limit(100)
        ).all()
    )
    rows.sort(key=lambda r: (-r[0].created_at.timestamp(), r[0].id))
    reviewers = reviewable_employees(
        session, principal, {row.employee_id for row, _ in rows}
    )
    delegated = {
        reviewer
        for reviewer in reviewers.values()
        if reviewer is not None and reviewer != principal.user_id
    }
    reviewer_names = user_names(session, principal.org_id, delegated)
    projected = _projections(
        session,
        principal.org_id,
        [
            row
            for row, _ in rows
            if row.status == CapacityRequestStatus.PENDING
            and reviewers.get(row.employee_id) is not None
        ],
    )
    data = [
        WorkloadRequestPublic(
            **row.model_dump(),
            employee_name=employee_name,
            on_behalf_of_name=reviewer_names.get(reviewer),
            projected_max_total_percent=projected.get(row.id, (None, True))[0],
            has_platform_baseline=projected.get(row.id, (None, True))[1],
        )
        for row, employee_name in rows
        if (reviewer := reviewers.get(row.employee_id)) is not None
    ]
    return WorkloadRequestList(data=data, count=len(data))


def preview_workload_request(
    principal: Principal, session: Session, request_id: UUID
) -> WorkloadRequestPreview:
    """Base load of the requester for every week the request covers.

    Uses the same authority as the decision (reviewer or reporting-line
    delegate), so it never widens the team load matrix visibility.
    """
    require_enabled(principal, session)
    row = session.exec(
        select(CapacityWorkloadRequest).where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            CapacityWorkloadRequest.id == request_id,
        )
    ).one_or_none()
    if row is None:
        raise CapacityNotFound()
    employee(principal, session, row.employee_id)
    if can_review(session, principal, row.employee_id) is None:
        raise CapacityNotFound()
    start = row.start_week or calendar.this_week(session, principal.org_id)
    end = max(row.end_week or start, start)
    loaded = calendar.loads(
        session,
        principal.org_id,
        [row.employee_id],
        start,
        (end - start).days // 7 + 1,
    )[row.employee_id]
    return WorkloadRequestPreview(
        request_id=row.id,
        employee_id=row.employee_id,
        start_week=start,
        end_week=end,
        weeks=[
            WorkloadRequestPreviewWeek(
                week_start=w.week_start,
                other_percent=w.other_percent,
                platform_percent=w.platform_percent,
            )
            for w in loaded
        ],
    )


def decide_workload_request(
    principal: Principal,
    session: Session,
    request_id: UUID,
    body: WorkloadDecisionInput,
    *,
    via: Via = "web",
    client_name: str | None = None,
) -> WorkloadRequestPublic:
    require_enabled(principal, session)
    row = session.exec(
        select(CapacityWorkloadRequest).where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            CapacityWorkloadRequest.id == request_id,
        )
    ).one_or_none()
    if row is None:
        raise CapacityNotFound()
    subject_row = employee(principal, session, row.employee_id, lock=True)
    manager_id = can_review(session, principal, row.employee_id)
    if manager_id is None:
        raise CapacityNotFound()
    row = session.exec(
        select(CapacityWorkloadRequest)
        .where(
            CapacityWorkloadRequest.org_id == principal.org_id,
            CapacityWorkloadRequest.id == request_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if row.status != CapacityRequestStatus.PENDING:
        raise CapacityConflict()
    if body.approve:
        peak, _ = _projections(session, principal.org_id, [row])[row.id]
        if peak is not None and peak > 100:
            raise HTTPException(422, "审批后总负荷将超过 100% 上限，不能批准")
    start = row.start_week or calendar.this_week(session, principal.org_id)
    end = row.end_week or start
    before = session.exec(
        select(CapacityWeek.other_percent).where(
            CapacityWeek.org_id == principal.org_id,
            CapacityWeek.employee_id == row.employee_id,
            CapacityWeek.week_start == start,
        )
    ).one_or_none()
    oid, eid = principal.org_id, row.employee_id
    bw: dict[str, dict[str, int | str | None]] = {}
    written: dict[str, JsonValue] = {}
    if body.approve:
        bw = ww.snapshot_employee_weeks(session, oid, eid, start, end)
        for offset in range((end - start).days // 7 + 1):
            set_week(
                principal,
                session,
                row.employee_id,
                row.requested_percent,
                start + timedelta(weeks=offset),
            )
        refresh_org_forecasts(session, oid, employee_ids=[eid])
        # Rollback compares these stamps so a later confirmation is never overwritten.
        written = {
            w.week_start.isoformat(): w.confirmed_at.isoformat()
            for w in session.exec(
                select(CapacityWeek).where(
                    CapacityWeek.org_id == oid,
                    CapacityWeek.employee_id == eid,
                    col(CapacityWeek.week_start).in_(
                        [date.fromisoformat(k) for k in bw]
                    ),
                )
            ).all()
        }
    row.status = (
        CapacityRequestStatus.APPROVED
        if body.approve
        else CapacityRequestStatus.RETURNED
    )
    row.decided_by_user_id, row.decided_for_user_id = (
        principal.user_id,
        manager_id if manager_id != principal.user_id else None,
    )
    now = utc_now()
    row.decided_at, row.decision_note = now, body.note
    session.add(row)
    # Close the reviewers' open to-dos so they leave the pending track once decided.
    session.exec(
        update(InboxItem)
        .where(
            col(InboxItem.org_id) == oid,
            col(InboxItem.target_type) == InboxTargetType.REVIEWS_WORKLOAD,
            col(InboxItem.done_at).is_(None),
            col(InboxItem.id).in_(
                select(CapacityInboxLink.inbox_item_id).where(
                    CapacityInboxLink.org_id == oid,
                    CapacityInboxLink.workload_request_id == row.id,
                )
            ),
        )
        .values(done_at=now, read_at=func.coalesce(InboxItem.read_at, now))
    )
    audit(
        principal,
        session,
        "capacity.workload_request_approved"
        if body.approve
        else "capacity.workload_request_returned",
        "capacity_workload_request",
        row.id,
        via,
        client_name,
        {
            "before_percent": before,
            "after_percent": row.requested_percent if body.approve else before,
            **(
                {
                    "employee_id": str(eid),
                    "start_week": start.isoformat(),
                    "end_week": end.isoformat(),
                    "before_weeks": cast("JsonValue", bw),
                    "written_weeks": written,
                }
                if body.approve
                else {}
            ),
            **(
                {
                    "acting_for_user_id": str(row.decided_for_user_id),
                    "delegation_mode": "org_hierarchy",
                }
                if row.decided_for_user_id is not None
                else {}
            ),
        },
    )
    if row.start_week or body.approve:
        msg_zh, msg_en = bilingual(
            "负荷调整申请已同意（周次 {start} 至 {end}）。请前往「我的负荷」查看处理结果。"
            if body.approve
            else "负荷调整申请已退回（周次 {start} 至 {end}）。请前往「我的负荷」查看处理结果。",
            start=start,
            end=end,
        )
    else:
        msg_zh, msg_en = bilingual(
            "负荷调整申请已同意。请前往「我的负荷」查看处理结果。"
            if body.approve
            else "负荷调整申请已退回。请前往「我的负荷」查看处理结果。"
        )
    notify_employee(
        principal,
        session,
        row.employee_id,
        msg_zh,
        message_en=msg_en,
        workload_request_id=row.id,
    )
    if row.decided_for_user_id is not None:
        assert principal.user_id is not None
        with use_locale("zh-CN"):
            actor_zh = user_names(session, principal.org_id, {principal.user_id}).get(
                principal.user_id, "上级审批人"
            )
            msg_zh = tr(
                "员工 {subject} 的负荷调整申请（已同意）已由上级 {actor} 代为审批"
                if body.approve
                else "员工 {subject} 的负荷调整申请（已退回）已由上级 {actor} 代为审批",
                subject=subject_row.display_name,
                actor=actor_zh,
            )
        with use_locale("en"):
            actor_en = user_names(session, principal.org_id, {principal.user_id}).get(
                principal.user_id, tr("上级审批人")
            )
            msg_en = tr(
                "员工 {subject} 的负荷调整申请（已同意）已由上级 {actor} 代为审批"
                if body.approve
                else "员工 {subject} 的负荷调整申请（已退回）已由上级 {actor} 代为审批",
                subject=subject_row.display_name,
                actor=actor_en,
            )
        notice = InboxItem(
            org_id=principal.org_id,
            recipient_user_id=row.decided_for_user_id,
            kind=InboxKind.CAPACITY,
            target_type=InboxTargetType.CAPACITY,
            message=msg_zh,
            message_en=msg_en,
        )
        add_item(session, notice)
        record_capacity_inbox_link(session, notice, workload_request_id=row.id)
    if body.approve:
        ex = {"request_id": str(row.id)}
        ww.defer_cap(session, oid, eid, (start, end), bw, "load_change", ex)
    return WorkloadRequestPublic.model_validate(row)


def _restore_workload_weeks(
    session: Session, principal: Principal, details: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """Put each approved week back to its pre-approval confirmed value (or none)."""
    weeks, written = details.get("before_weeks"), details.get("written_weeks")
    if (
        not isinstance(weeks, dict)
        or not isinstance(written, dict)
        or not details.get("employee_id")
    ):
        raise HTTPException(422, "该事件不支持撤回")
    oid, eid = principal.org_id, UUID(str(details["employee_id"]))
    if principal.employee_id == eid:
        raise HTTPException(403, "不能撤回本人负荷的审批，请由其他管理员处理")
    employee(principal, session, eid, lock=True)
    current = {
        w.week_start: w
        for w in session.exec(
            select(CapacityWeek).where(
                CapacityWeek.org_id == oid, CapacityWeek.employee_id == eid
            )
        ).all()
    }
    for key in weeks:
        row, stamp = current.get(date.fromisoformat(key)), written.get(key)
        if (
            row is None
            or not isinstance(stamp, str)
            or row.confirmed_at != datetime.fromisoformat(stamp)
        ):
            raise HTTPException(409, "该周负荷已有更新，无法撤回")
    previous: dict[str, JsonValue] = {}
    restored: dict[str, JsonValue] = {}
    for key, snap in weeks.items():
        week = date.fromisoformat(key)
        percent = snap.get("other_percent") if isinstance(snap, dict) else None
        previous[key] = current[week].other_percent if week in current else None
        restored[key] = percent
        confirmed_at, confirmed_by = (
            (snap.get("confirmed_at"), snap.get("confirmed_by_user_id"))
            if isinstance(snap, dict)
            else (None, None)
        )
        if percent is None and week in current:
            session.delete(current[week])
        elif isinstance(percent, int) and isinstance(confirmed_at, str):
            # Restore the original stamp; the rolling-back admin stays in the audit event.
            row = current[week]
            row.other_percent = percent
            row.confirmed_at = datetime.fromisoformat(confirmed_at)
            if isinstance(confirmed_by, str):
                row.confirmed_by_user_id = UUID(confirmed_by)
            session.add(row)
        elif isinstance(percent, int):
            ww.set_week(principal, session, eid, percent, week)  # pre-metadata events
    session.flush()
    refresh_org_forecasts(session, oid, employee_ids=[eid])
    return previous, restored


register_policy_restorer(
    "capacity.workload_request_approved", _restore_workload_weeks, uses_details=True
)
