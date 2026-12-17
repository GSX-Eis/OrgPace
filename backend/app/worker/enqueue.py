"""Lightweight async task enqueue helpers safe for L0 and L2 callers."""

import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from procrastinate import App, SyncPsycopgConnector
from sqlmodel import Session

logger = logging.getLogger(__name__)


def defer_rt_feedback(
    session: Session,
    org_id: UUID,
    trigger_kind: str,
    employee_id: UUID | None = None,
    payload: Mapping[str, Any] | None = None,
) -> None:
    """Best-effort enqueue of collab.evaluate_rt_feedback in caller transaction."""
    try:
        raw_connection = getattr(session.connection(), "connection", None)
        driver_connection = getattr(raw_connection, "driver_connection", None)
        if driver_connection is None:
            return
        task = App(connector=SyncPsycopgConnector()).configure_task(
            "collab.evaluate_rt_feedback", connection=driver_connection
        )
        with session.begin_nested():
            task.defer(
                org_id=str(org_id),
                trigger_kind=trigger_kind,
                employee_id=str(employee_id) if employee_id is not None else None,
                payload=dict(payload) if payload is not None else None,
            )
    except Exception as exc:
        logger.warning("Enqueue RT feedback %s failed (%s)", org_id, type(exc).__name__)
