from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.domains.base import utc_now
from app.domains.capacity.models import (
    CapacitySetting,
    CapacityUnavailability,
    CapacityWeek,
    CapacityWeekForecast,
    ForecastSource,
)
from app.domains.collab.graph_store import PendingHoldEntry, load_pending_holds
from app.domains.collab.models import CollabCommitment, CommitmentStatus
from app.domains.org.timezone import read_timezone

FRESH_DAYS = 28
MAX_WORKLOAD_WEEKS = 26


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def this_week(session: Session, org_id: UUID) -> date:
    return week_start(
        utc_now().astimezone(ZoneInfo(read_timezone(session, org_id).timezone)).date()
    )


LoadState = Literal["unconfirmed", "regular", "elastic", "over_limit"]


def compute_load_state(
    total_percent: int | None,
    *,
    regular_cap: int = 70,
    elastic_cap: int = 100,
    confirmed: bool = True,
) -> LoadState:
    if not confirmed or total_percent is None:
        return "unconfirmed"
    if total_percent > elastic_cap:
        return "over_limit"
    if total_percent > regular_cap:
        return "elastic"
    return "regular"


class HoldLoad(BaseModel):
    allocation_percent: int
    expires_at: datetime


class WeekLoad(BaseModel):
    week_start: date
    capacity_percent: int
    other_percent: int | None
    platform_percent: int
    hold_percent: int = 0
    holds: list[HoldLoad] = Field(default_factory=list)
    status: Literal["unconfirmed", "confirmed", "stale"]
    load_state: LoadState = "unconfirmed"
    confirmed_at: datetime | None
    legacy_start: bool
    forecast_other_percent: int | None = None
    forecast_source: Literal["agent_auto", "manager_override"] | None = None
    forecast_basis: str | None = None
    forecast_policy_label: str | None = None
    forecast_events: list[str] = Field(default_factory=list)


def format_forecast_event_label(
    title: str, modifier_kind: str, modifier_value: float
) -> str:
    """Format a forecast event badge label consistently across engine and calendar."""
    if modifier_kind == "multiplier":
        return f"{title}（×{modifier_value:g}）"
    return f"{title}（{modifier_value:+g}%）"


def _extract_forecast_events(signals: Mapping[str, object]) -> list[str]:
    raw_events = signals.get("applied_events")
    if not isinstance(raw_events, list):
        return []
    labels: list[str] = []
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        kind = item.get("modifier_kind")
        value = item.get("modifier_value")
        if (
            isinstance(title, str)
            and isinstance(kind, str)
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            labels.append(format_forecast_event_label(title, kind, float(value)))
    return labels


def loads(
    session: Session,
    org_id: UUID,
    employee_ids: list[UUID],
    from_week: date,
    weeks: int,
    *,
    now: datetime | None = None,
    spans: Mapping[UUID, tuple[date, int]] | None = None,
) -> dict[UUID, list[WeekLoad]]:
    """Weekly loads per employee.

    `spans` gives an employee its own `(first_week, weeks)`; the reads stay one
    batch over the envelope of all spans, but only each span's weeks are built.
    """
    if not employee_ids:
        return {}
    effective = {e: (spans or {}).get(e, (from_week, weeks)) for e in employee_ids}
    live = [(first, count) for first, count in effective.values() if count > 0]
    if not live:
        return {employee_id: [] for employee_id in employee_ids}
    from_week = min(first for first, _ in live)
    end = max(first + timedelta(weeks=count) for first, count in live)
    end_inclusive = end - timedelta(days=1)
    records = {
        (r.employee_id, r.week_start): r
        for r in session.exec(
            select(CapacityWeek).where(
                CapacityWeek.org_id == org_id,
                col(CapacityWeek.employee_id).in_(employee_ids),
                CapacityWeek.week_start >= from_week,
                CapacityWeek.week_start < end,
            )
        ).all()
    }
    unavailable = session.exec(
        select(CapacityUnavailability).where(
            CapacityUnavailability.org_id == org_id,
            col(CapacityUnavailability.employee_id).in_(employee_ids),
            CapacityUnavailability.end_date >= from_week,
            CapacityUnavailability.start_date < end,
        )
    ).all()
    forecasts = {
        (f.employee_id, f.week_start): f
        for f in session.exec(
            select(CapacityWeekForecast).where(
                CapacityWeekForecast.org_id == org_id,
                col(CapacityWeekForecast.employee_id).in_(employee_ids),
                CapacityWeekForecast.week_start >= from_week,
                CapacityWeekForecast.week_start < end,
            )
        ).all()
    }
    commitments_by_emp: dict[UUID, list[CollabCommitment]] = defaultdict(list)
    for commitment in session.exec(
        select(CollabCommitment).where(
            CollabCommitment.org_id == org_id,
            col(CollabCommitment.employee_id).in_(employee_ids),
            CollabCommitment.status == CommitmentStatus.ACTIVE,
            CollabCommitment.end_date >= from_week,
            CollabCommitment.start_date < end,
        )
    ).all():
        commitments_by_emp[commitment.employee_id].append(commitment)
    eff_now = now if now is not None else utc_now()
    holds_by_emp: dict[UUID, list[PendingHoldEntry]] = defaultdict(list)
    for entry in load_pending_holds(
        session,
        org_id,
        valid_employee_ids=employee_ids,
        window_start=from_week,
        window_end=end_inclusive,
        now=eff_now,
    ):
        holds_by_emp[UUID(entry.edge.person_id)].append(entry)
    setting = session.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == org_id)
    ).one_or_none()
    default_regular_cap = (
        setting.default_allocation_cap_percent if setting is not None else 70
    )
    cutoff = eff_now - timedelta(days=FRESH_DAYS)
    result: dict[UUID, list[WeekLoad]] = {}
    for employee_id in employee_ids:
        result[employee_id] = []
        emp_commitments = commitments_by_emp.get(employee_id, ())
        emp_holds = holds_by_emp.get(employee_id, ())
        emp_first, emp_weeks = effective[employee_id]
        for offset in range(max(emp_weeks, 0)):
            start = emp_first + timedelta(weeks=offset)
            week_end = start + timedelta(days=6)
            record = records.get((employee_id, start))
            days = sum(
                not any(
                    u.employee_id == employee_id
                    and u.start_date <= start + timedelta(days=d) <= u.end_date
                    for u in unavailable
                )
                for d in range(5)
            )
            committed = sum(
                c.allocation_percent
                for c in emp_commitments
                if c.start_date <= week_end and c.end_date >= start
            )
            details = [
                HoldLoad(
                    allocation_percent=entry.edge.allocation_percent,
                    expires_at=entry.patch.hold_expires_at,
                )
                for entry in emp_holds
                if entry.patch.hold_expires_at is not None
                and entry.edge.start_date <= week_end
                and entry.edge.end_date >= start
            ]
            held = sum(h.allocation_percent for h in details)
            status: Literal["unconfirmed", "confirmed", "stale"] = (
                "unconfirmed"
                if record is None
                else "stale"
                if record.confirmed_at < cutoff
                else "confirmed"
            )
            forecast = (
                forecasts.get((employee_id, start)) if status != "confirmed" else None
            )
            forecast_source: Literal["agent_auto", "manager_override"] | None = (
                None
                if forecast is None
                else "manager_override"
                if forecast.source == ForecastSource.MANAGER_OVERRIDE
                else "agent_auto"
            )
            forecast_policy_label = (
                raw_label
                if forecast is not None
                and isinstance(raw_label := forecast.signals.get("policy_label"), str)
                else None
            )
            forecast_events = (
                _extract_forecast_events(forecast.signals)
                if forecast is not None
                else []
            )
            cap_pct = 100 * days // 5
            platform_pct = committed + held
            total_pct = None if record is None else record.other_percent + platform_pct
            load_state = compute_load_state(
                total_pct,
                regular_cap=min(cap_pct, default_regular_cap),
                elastic_cap=min(100, cap_pct),
                confirmed=(status == "confirmed"),
            )
            result[employee_id].append(
                WeekLoad(
                    week_start=start,
                    capacity_percent=cap_pct,
                    other_percent=record.other_percent if record else None,
                    platform_percent=platform_pct,
                    hold_percent=held,
                    holds=details,
                    status=status,
                    load_state=load_state,
                    confirmed_at=record.confirmed_at if record else None,
                    legacy_start=False,
                    forecast_other_percent=(
                        forecast.forecast_other_percent if forecast else None
                    ),
                    forecast_source=forecast_source,
                    forecast_basis=forecast.basis_summary if forecast else None,
                    forecast_policy_label=forecast_policy_label,
                    forecast_events=forecast_events,
                )
            )
    return result


def shortfalls(
    week_loads: list[WeekLoad], allocation_percent: int
) -> tuple[list[date], list[tuple[date, int]]]:
    unconfirmed = [w.week_start for w in week_loads if w.status != "confirmed"]
    over = [
        (
            w.week_start,
            w.other_percent
            + w.platform_percent
            + allocation_percent
            - w.capacity_percent,
        )
        for w in week_loads
        if w.other_percent is not None
        and w.other_percent + w.platform_percent + allocation_percent
        > w.capacity_percent
    ]
    return unconfirmed, over
