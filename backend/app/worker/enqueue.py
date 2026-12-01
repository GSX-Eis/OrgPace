"""Lightweight async task enqueue helpers safe for L0 and L2 callers."""

import logging
from typing import Any
from uuid import UUID

from sqlmodel import Session

logger = logging.getLogger(__name__)


def defer_rt_feedback(
    s: Session, o: UUID, k: str, e: UUID | None = None, pl: Any = None
) -> None:
    """Best-effort enqueue of collab.evaluate_rt_feedback in caller transaction."""
    from app.worker.app import app as wa

    conn = getattr(s.connection(), "connection", None)
    if (dc := getattr(conn, "driver_connection", None)) is None:
        return
    eid, pd = (str(e) if e else None), (dict(pl) if pl is not None else None)
    t = wa.configure_task("collab.evaluate_rt_feedback", connection=dc)
    try:
        with s.begin_nested():
            t.defer(org_id=str(o), trigger_kind=k, employee_id=eid, payload=pd)
    except Exception as exc:
        logger.warning("Enqueue RT feedback %s failed (%s)", o, type(exc).__name__)
