from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator
from sqlmodel import SQLModel

from app.domains.change_request.models import ItemDecision, RequestStatus, SubmissionVia
from app.domains.change_request.schemas import ChangeItemPublic, ToolInput
from app.domains.evidence.schemas import EvidenceDetail
from app.domains.profile.schemas import ClaimPublic
from app.i18n import tr


class ReviewSummary(SQLModel):
    id: UUID
    subject_employee_id: UUID
    employee_name: str
    department_name: str | None
    submitted_at: datetime | None
    submitted_via: SubmissionVia | None
    client_name: str | None
    owner_reviewed: bool
    item_count: int
    can_decide: bool
    unavailable_reason: str | None = None
    revision: int
    acting_for_name: str | None = None
    has_employee_feedback: bool = False
    capability_preview: list[str] = []
    safe_batch_eligible: bool = False
    batch_block_reasons: list[str] = []


class PendingReviews(SQLModel):
    data: list[ReviewSummary]
    count: int


class ReviewItem(SQLModel):
    before: ClaimPublic | None
    after: ChangeItemPublic
    evidence: list[EvidenceDetail]
    jira_only: bool
    approvable: bool
    approval_blocked_reason: str | None


class ReviewDetail(SQLModel):
    acting_for_name: str | None = None
    assignment_reason: str | None = None
    owner_reviewed: bool = True
    submitted_via: SubmissionVia | None = None
    client_name: str | None = None
    id: UUID
    revision: int
    items: list[ReviewItem]


class DecisionInput(ToolInput):
    item_id: UUID
    decision: Literal[ItemDecision.APPROVED, ItemDecision.REJECTED]
    reason: str | None = None

    @model_validator(mode="after")
    def require_reason(self) -> DecisionInput:
        if self.decision != ItemDecision.APPROVED and not (self.reason or "").strip():
            raise ValueError(tr("拒绝必须填写原因"))
        return self


class DecideInput(ToolInput):
    revision: int = Field(ge=1)
    decisions: list[DecisionInput] = Field(min_length=1)
    comment: str | None = None


class DecisionResult(SQLModel):
    request_id: UUID
    decision_id: UUID
    status: RequestStatus
    revision: int
    published_version_id: UUID | None
    returned_request_id: UUID | None
    audit_event_id: UUID | None = None


class BatchApproveItem(ToolInput):
    request_id: UUID
    revision: int = Field(ge=1)


class BatchApproveInput(ToolInput):
    items: list[BatchApproveItem] = Field(min_length=1, max_length=50)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def strict_true(cls, value: object) -> object:
        # Pydantic's lax Literal[True] also accepts 1 and 1.0.
        if value is not True:
            raise ValueError(tr("批量审批必须显式确认"))
        return value

    @model_validator(mode="after")
    def unique_requests(self) -> BatchApproveInput:
        if len({i.request_id for i in self.items}) != len(self.items):
            raise ValueError(tr("同一请求不能重复批量审批"))
        return self


class BatchApproveRow(SQLModel):
    request_id: UUID
    decision_id: UUID
    published_version_id: UUID | None
    audit_event_id: UUID | None
    acting_for_name: str | None


class BatchApproveResult(SQLModel):
    data: list[BatchApproveRow]
