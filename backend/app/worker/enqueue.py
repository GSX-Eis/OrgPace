"""Lightweight async task enqueue helpers safe for L0 and L2 callers."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlmodel import Session

logger = logging.getLogger(__name__)


def defer_rt_feedback(
    session: Session,
    org_id: UUID,
    *,
    trigger_kind: str,
    employee_id: UUID | None = None,
    payload: Mapping[str, Any] | None = None,
) -> None:
    """Best-effort enqueue of collab.evaluate_rt_feedback inside the caller transaction."""
    from app.worker import app as worker_app_mod

    conn = getattr(session.connection(), "connection", None)
    if (dc := getattr(conn, "driver_connection", None)) is None:
        return
    eid = str(employee_id) if employee_id is not None else None
    pl = dict(payload) if payload is not None else None
    try:
        with session.begin_nested():
            task = worker_app_mod.app.configure_task(
                "collab.evaluate_rt_feedback", connection=dc
            )
            task.defer(
                org_id=str(org_id),
                trigger_kind=trigger_kind,
                employee_id=eid,
                payload=pl,
            )
    except Exception as exc:
        logger.warning(
            "Failed to enqueue RT feedback for %s (%s)", org_id, type(exc).__name__
        )
