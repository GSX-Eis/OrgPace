from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.domains.base import TenantRecord, enum_type, tenant_fk, utc_now


def member_fk(column: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["org_id", column], ["org_membership.org_id", "org_membership.user_id"]
    )


class RequesterPolicy(StrEnum):
    EVERYONE = "everyone"
    MANAGERS = "managers"


class CapacityRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    RETURNED = "returned"


class ForecastSource(StrEnum):
    AGENT_AUTO = "agent_auto"
    MANAGER_OVERRIDE = "manager_override"


class ForecastPreset(StrEnum):  # deprecated: retained until drop migration
    PULSE = "pulse"
    PROJECT = "project"
    CYCLICAL = "cyclical"
    CUSTOM = "custom"


class ForecastModifierKind(StrEnum):
    MULTIPLIER = "multiplier"
    DELTA = "delta"


class VisibilityMode(StrEnum):
    OPEN = "open"
    DEPARTMENT_SCOPED = "department_scoped"


class ApprovalMode(StrEnum):
    DIRECT_CONSENT = "direct_consent"
    MANAGER_ROUTED = "manager_routed"


class CapacitySetting(TenantRecord, table=True):
    __tablename__ = "capacity_setting"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id"),
        member_fk("updated_by_user_id"),
        CheckConstraint(
            "default_allocation_cap_percent BETWEEN 50 AND 100",
            name="capacity_setting_default_cap",
        ),
        CheckConstraint(
            "visibility_mode IN ('open', 'department_scoped')",
            name="capacity_setting_visibility_mode",
        ),
        CheckConstraint(
            "approval_mode IN ('direct_consent', 'manager_routed')",
            name="capacity_setting_approval_mode",
        ),
    )
    enabled: bool = False
    requester_policy: RequesterPolicy = Field(
        default=RequesterPolicy.EVERYONE, sa_type=enum_type(RequesterPolicy)
    )
    default_allocation_cap_percent: int = 70
    visibility_mode: VisibilityMode = Field(
        default=VisibilityMode.DEPARTMENT_SCOPED,
        sa_type=enum_type(VisibilityMode),
        sa_column_kwargs={"server_default": "department_scoped"},
    )
    approval_mode: ApprovalMode = Field(
        default=ApprovalMode.MANAGER_ROUTED,
        sa_type=enum_type(ApprovalMode),
        sa_column_kwargs={"server_default": "manager_routed"},
    )
    updated_by_user_id: UUID
    updated_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )


class CapacityWeek(TenantRecord, table=True):
    __tablename__ = "capacity_week"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "employee_id", "week_start"),
        tenant_fk("employee_id", "employee"),
        member_fk("confirmed_by_user_id"),
        CheckConstraint("other_percent BETWEEN 0 AND 200", name="week_percent"),
        CheckConstraint("extract(isodow from week_start) = 1", name="week_monday"),
    )
    employee_id: UUID
    week_start: date
    other_percent: int
    confirmed_by_user_id: UUID
    confirmed_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )


class CapacityUnavailability(TenantRecord, table=True):
    __tablename__ = "capacity_unavailability"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        tenant_fk("employee_id", "employee"),
        member_fk("created_by_user_id"),
        Index(
            "ix_capacity_unavailability_org_emp_dates",
            "org_id",
            "employee_id",
            "start_date",
            "end_date",
        ),
        CheckConstraint("end_date >= start_date", name="unavailability_dates"),
    )
    employee_id: UUID
    start_date: date
    end_date: date
    created_by_user_id: UUID


class CapacityDecision(SQLModel):
    status: CapacityRequestStatus = Field(
        default=CapacityRequestStatus.PENDING, sa_type=enum_type(CapacityRequestStatus)
    )
    reason: str = Field(min_length=1, max_length=500)
    decided_by_user_id: UUID | None = None
    decided_for_user_id: UUID | None = None
    decision_note: str | None = Field(default=None, max_length=500)
    decided_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class CapacityWorkloadRequest(CapacityDecision, TenantRecord, table=True):
    __tablename__ = "capacity_workload_request"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        tenant_fk("employee_id", "employee"),
        member_fk("decided_by_user_id"),
        member_fk("decided_for_user_id"),
        CheckConstraint(
            "requested_percent BETWEEN 0 AND 200", name="requested_percent"
        ),
        CheckConstraint("length(reason) BETWEEN 1 AND 500", name="workload_reason"),
        CheckConstraint(
            "(start_week IS NULL AND end_week IS NULL) OR "
            "(start_week IS NOT NULL AND end_week IS NOT NULL AND start_week <= end_week "
            "AND extract(isodow from start_week) = 1 AND extract(isodow from end_week) = 1)",
            name="request_weeks",
        ),
        Index(
            "uq_capacity_workload_pending",
            "org_id",
            "employee_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )
    employee_id: UUID
    requested_percent: int
    start_week: date | None = None
    end_week: date | None = None


class CapacityInboxLink(TenantRecord, table=True):
    __tablename__ = "capacity_inbox_link"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "inbox_item_id"),
        ForeignKeyConstraint(
            ["org_id", "inbox_item_id"],
            ["inbox_item.org_id", "inbox_item.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "workload_request_id"],
            ["capacity_workload_request.org_id", "capacity_workload_request.id"],
            name="fk_capacity_inbox_link_workload_request",
            ondelete="SET NULL (workload_request_id)",
        ),
    )
    # Covered by the (org_id, id) and (org_id, inbox_item_id) leading unique indexes.
    org_id: UUID = Field(foreign_key="organization.id", index=False)
    inbox_item_id: UUID
    workload_request_id: UUID | None = None


class CapacityCarryOver(TenantRecord, table=True):
    __tablename__ = "capacity_carry_over"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        member_fk("created_by_user_id"),
        member_fk("reverted_by_user_id"),
    )
    created_by_user_id: UUID
    reverted_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    reverted_by_user_id: UUID | None = None


class CapacityCarryOverItem(TenantRecord, table=True):
    __tablename__ = "capacity_carry_over_item"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "batch_id", "employee_id", "week_start"),
        tenant_fk("batch_id", "capacity_carry_over"),
        tenant_fk("employee_id", "employee"),
        member_fk("before_confirmed_by_user_id"),
        CheckConstraint(
            "extract(isodow from week_start) = 1",
            name="carry_over_week_monday",
        ),
        CheckConstraint(
            "extract(isodow from baseline_week_start) = 1",
            name="carry_over_baseline_monday",
        ),
        CheckConstraint(
            "after_percent BETWEEN 0 AND 200",
            name="carry_over_after_percent",
        ),
        CheckConstraint(
            "before_percent IS NULL OR before_percent BETWEEN 0 AND 200",
            name="carry_over_before_percent",
        ),
    )
    batch_id: UUID
    employee_id: UUID
    week_start: date
    baseline_week_start: date
    after_percent: int
    after_confirmed_at: datetime = Field(sa_type=DateTime(timezone=True))
    before_percent: int | None = None
    before_confirmed_by_user_id: UUID | None = None
    before_confirmed_at: datetime | None = Field(
        default=None, sa_type=DateTime(timezone=True)
    )


class CapacityWeekForecast(TenantRecord, table=True):
    __tablename__ = "capacity_week_forecast"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "employee_id", "week_start"),
        tenant_fk("employee_id", "employee"),
        member_fk("updated_by_user_id"),
        CheckConstraint(
            "extract(isodow from week_start) = 1", name="forecast_week_monday"
        ),
        CheckConstraint(
            "forecast_other_percent BETWEEN 0 AND 200", name="forecast_other_percent"
        ),
    )
    employee_id: UUID
    week_start: date
    forecast_other_percent: int
    source: ForecastSource = Field(sa_type=enum_type(ForecastSource))
    basis_summary: str = Field(max_length=300)
    signals: dict[str, JsonValue] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    generated_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )
    updated_by_user_id: UUID | None = None


class CapacityForecastPolicy(TenantRecord, table=True):
    __tablename__ = "capacity_forecast_policy"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint(
            "org_id",
            "department_id",
            "job_family",
            name="uq_forecast_policy_scope",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.id"],
            ondelete="CASCADE",
        ),
        member_fk("updated_by_user_id"),
        CheckConstraint(
            "job_family IS NULL OR length(trim(job_family)) BETWEEN 1 AND 50",
            name="forecast_policy_job_family",
        ),
        CheckConstraint(
            "baseline_percent BETWEEN 0 AND 150",
            name="forecast_policy_baseline",
        ),
        CheckConstraint(
            "near_weeks BETWEEN 0 AND 12",
            name="forecast_policy_near_weeks",
        ),
        CheckConstraint(
            "decay_rate >= 0.0 AND decay_rate <= 1.0",
            name="forecast_policy_decay_rate",
        ),
    )
    department_id: UUID | None = None
    job_family: str | None = Field(default=None, max_length=50)
    # deprecated: retained until drop migration (preset, baseline_percent, near_weeks,
    # bidirectional_regression, use_jira_signal, use_assignment_signal)
    preset: ForecastPreset | None = Field(
        default=None, sa_type=enum_type(ForecastPreset)
    )
    baseline_percent: int
    near_weeks: int = 4
    decay_rate: float = 0.5
    bidirectional_regression: bool = True
    use_jira_signal: bool = True
    use_assignment_signal: bool = True
    note: str | None = Field(default=None, max_length=200)
    updated_by_user_id: UUID
    updated_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )


class CapacityForecastEvent(TenantRecord, table=True):
    __tablename__ = "capacity_forecast_event"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.id"],
            ondelete="CASCADE",
        ),
        member_fk("created_by_user_id"),
        member_fk("updated_by_user_id"),
        Index("ix_forecast_event_org_weeks", "org_id", "start_week", "end_week"),
        CheckConstraint(
            "job_family IS NULL OR length(trim(job_family)) BETWEEN 1 AND 50",
            name="forecast_event_job_family",
        ),
        CheckConstraint(
            "length(trim(title)) BETWEEN 1 AND 100",
            name="forecast_event_title",
        ),
        CheckConstraint(
            "extract(isodow from start_week) = 1 AND extract(isodow from end_week) = 1 "
            "AND start_week <= end_week AND end_week <= start_week + 175",
            name="forecast_event_weeks",
        ),
        CheckConstraint(
            "(modifier_kind = 'multiplier' AND modifier_value >= 0.0 AND modifier_value <= 2.0) "
            "OR (modifier_kind = 'delta' AND modifier_value >= -100.0 AND modifier_value <= 100.0)",
            name="forecast_event_modifier",
        ),
        CheckConstraint(
            "length(trim(reason)) BETWEEN 1 AND 300",
            name="forecast_event_reason",
        ),
    )
    department_id: UUID | None = None
    job_family: str | None = Field(default=None, max_length=50)
    title: str = Field(max_length=100)
    start_week: date
    end_week: date
    modifier_kind: ForecastModifierKind = Field(sa_type=enum_type(ForecastModifierKind))
    modifier_value: float
    reason: str = Field(max_length=300)
    created_by_user_id: UUID
    updated_by_user_id: UUID
    updated_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )
