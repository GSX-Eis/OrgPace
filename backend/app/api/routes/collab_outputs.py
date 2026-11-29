"""Read-only Schedule, Workload, Dependency, and Feasibility output API routes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.domains.collab import outputs

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


@dataclass(frozen=True, slots=True)
class _OutputQuery:
    goal_ids: list[UUID] | None
    person_ids: list[UUID] | None
    window_start: date | None
    window_end: date | None
    allow_elastic: bool


def _output_query(
    goal_ids: list[UUID] | None = Query(default=None),
    person_ids: list[UUID] | None = Query(default=None),
    window_start: date | None = None,
    window_end: date | None = None,
    allow_elastic: bool = False,
) -> _OutputQuery:
    return _OutputQuery(goal_ids, person_ids, window_start, window_end, allow_elastic)


_ScopeDep = Annotated[_OutputQuery, Depends(_output_query)]


@router.get("/outputs/schedule")
def read_schedule_output(
    principal: OrgPrincipalDep, session: SessionDep, q: _ScopeDep
) -> outputs.ScheduleOutput:
    return outputs.get_schedule_output(
        principal,
        session,
        goal_ids=q.goal_ids,
        person_ids=q.person_ids,
        window_start=q.window_start,
        window_end=q.window_end,
        allow_elastic=q.allow_elastic,
    )


@router.get("/outputs/workload")
def read_workload_output(
    principal: OrgPrincipalDep, session: SessionDep, q: _ScopeDep
) -> outputs.WorkloadOutput:
    return outputs.get_workload_output(
        principal,
        session,
        goal_ids=q.goal_ids,
        person_ids=q.person_ids,
        window_start=q.window_start,
        window_end=q.window_end,
        allow_elastic=q.allow_elastic,
    )


@router.get("/outputs/dependency")
def read_dependency_output(
    principal: OrgPrincipalDep,
    session: SessionDep,
    q: _ScopeDep,
    patch_id: UUID | None = None,
    delay_work_id: UUID | None = None,
    delay_days: int | None = Query(default=None, ge=0),
) -> outputs.DependencyOutput:
    return outputs.get_dependency_output(
        principal,
        session,
        goal_ids=q.goal_ids,
        person_ids=q.person_ids,
        window_start=q.window_start,
        window_end=q.window_end,
        allow_elastic=q.allow_elastic,
        sandbox_patch_id=patch_id,
        delay_work_id=delay_work_id,
        delay_days=delay_days,
    )


@router.post("/feasibility")
def evaluate_collab_feasibility(
    principal: OrgPrincipalDep,
    session: SessionDep,
    body: outputs.FeasibilityInput,
) -> outputs.FeasibilityOutput:
    return outputs.evaluate_feasibility(principal, session, body)
