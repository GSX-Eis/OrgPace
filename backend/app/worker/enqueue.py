"""Lightweight async task enqueue helpers safe for L0 and L2 callers."""

import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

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
    from app.worker.app import app as wa

    conn = getattr(session.connection(), "connection", None)
    if (dc := getattr(conn, "driver_connection", None)) is None:
        return
    eid = str(employee_id) if employee_id is not None else None
    pl = dict(payload) if payload is not None else None
    kw = {"org_id": str(org_id), "trigger_kind": trigger_kind}
    try:
        with session.begin_nested():
            wa.configure_task("collab.evaluate_rt_feedback", connection=dc).defer(
                employee_id=eid, payload=pl, **kw
            )
    except Exception as exc:
        logger.warning("Enqueue RT feedback %s failed (%s)", org_id, type(exc).__name__)
