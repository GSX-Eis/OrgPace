import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

from procrastinate.exceptions import JobRetry
from procrastinate.job_context import JobContext
from procrastinate.jobs import Job
from procrastinate.retry import BaseRetryStrategy
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.core.db import engine
from app.domains.base import utc_now
from app.domains.capacity.forecast import refresh_org_forecasts
from app.domains.capacity.proposal import expire
from app.domains.capacity.tracking import recompute
from app.domains.chat_runtime.store import cleanup_messages
from app.domains.collab.commit_gate import expire_patches
from app.domains.collab.rt_feedback import evaluate_rt_feedback_for_org
from app.domains.collab.tracking import refresh_tracking_for_org
from app.domains.drafting.department_defaults import fill_department_defaults
from app.domains.drafting.incremental import run_incremental
from app.domains.drafting.reminders import dispatch_due_reminders
from app.domains.drafting.service import run_drafting
from app.domains.im import notifications as _im_notifications  # noqa: F401
from app.domains.im.admin_todos import dispatch_admin_todos
from app.domains.im.binding import cleanup_events
from app.domains.org.models import Organization
from app.domains.setup import wizard as _setup_wizard  # noqa: F401
from app.domains.source.schedule import dispatch_due_syncs
from app.domains.source.sync import execute_sync
from app.worker.app import app
from app.worker.health import write_heartbeat
from app.worker.tenant import tenant_task

logger = logging.getLogger(__name__)


class SyncRetry(BaseRetryStrategy):
    def get_retry_exception(
        self, exception: BaseException, job: Job
    ) -> JobRetry | None:
        return exception if isinstance(exception, JobRetry) else None


@app.periodic(cron="* * * * *")
@app.task(name="system.heartbeat", queueing_lock="system_heartbeat")
def heartbeat(timestamp: int) -> None:  # noqa: ARG001
    write_heartbeat(engine)


@app.task(name="system.ping")
async def ping() -> None:
    """Verify queue execution without accessing tenant data or external services."""


@app.periodic(cron="*/5 * * * *")
@app.task(name="bot.cleanup_messages", queueing_lock="bot_cleanup_messages")
def cleanup_bot_messages(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        cleanup_messages(session, utc_now())
        cleanup_events(session)


@app.periodic(cron="*/5 * * * *")
@app.task(name="capacity.expire_proposals", queueing_lock="capacity_expire_proposals")
def expire_proposals(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        org_ids = session.exec(
            select(Organization.id).order_by(col(Organization.id))
        ).all()
    for org_id in org_ids:
        with Session(engine) as session:
            try:
                expire(Principal.system_worker(org_id), session)
                session.commit()
            except Exception as exc:
                session.rollback()
                logger.error(
                    "Proposal expiration failed for org %s (%s)",
                    org_id,
                    type(exc).__name__,
                )


@app.periodic(cron="0 0 * * *")
@app.task(name="capacity.refresh_tracking", queueing_lock="capacity_refresh_tracking")
def refresh_tracking(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        org_ids = session.exec(
            select(Organization.id).order_by(col(Organization.id))
        ).all()
    for org_id in org_ids:
        with Session(engine) as session:
            try:
                tenant_task(
                    org_id, lambda principal: recompute(session, principal.org_id)
                )
                session.commit()
            except Exception as exc:
                session.rollback()
                logger.warning(
                    "Daily tracking refresh failed for org %s (%s)",
                    org_id,
                    type(exc).__name__,
                )


@app.periodic(cron="0 * * * *")
@app.task(name="capacity.refresh_forecasts", queueing_lock="capacity_refresh_forecasts")
def refresh_forecasts(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        org_ids = session.exec(
            select(Organization.id).order_by(col(Organization.id))
        ).all()
    for org_id in org_ids:
        with Session(engine) as session:
            try:
                tenant_task(
                    org_id,
                    lambda principal: refresh_org_forecasts(session, principal.org_id),
                )
                session.commit()
            except Exception as exc:
                session.rollback()
                logger.warning(
                    "Hourly forecast refresh failed for org %s (%s)",
                    org_id,
                    type(exc).__name__,
                )


@app.periodic(cron="*/5 * * * *")
@app.task(
    name="system.retry_stalled_jobs",
    queueing_lock="retry_stalled_jobs",
    pass_context=True,
)
async def retry_stalled_jobs(context: JobContext, timestamp: int) -> None:  # noqa: ARG001
    for job in await app.job_manager.get_stalled_jobs():
        await app.job_manager.retry_job(job)


@app.task(name="profiles.draft_initial")
def draft_initial(org_id: str, employee_ids: list[str] | None = None) -> None:
    tenant_task(UUID(org_id), lambda principal: run_drafting(principal, employee_ids))


@app.task(name="sources.sync_run", retry=SyncRetry())
def sync_run(org_id: str, run_id: str, initial_attempts: int = 0) -> None:
    tenant_task(
        UUID(org_id),
        lambda principal: execute_sync(
            principal, UUID(run_id), initial_attempts, after_ingest=recompute
        ),
    )


@app.task(name="profiles.draft_incremental")
def draft_incremental(org_id: str, employee_ids: list[str] | None = None) -> None:
    tenant_task(
        UUID(org_id), lambda principal: run_incremental(principal, employee_ids)
    )


@app.periodic(cron="0 * * * *")
@app.task(name="sources.dispatch_scheduled")
def dispatch_scheduled(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        dispatch_due_syncs(session, utc_now())


@app.periodic(cron="0 * * * *")
@app.task(name="profiles.dispatch_reminders")
def dispatch_reminders(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        dispatch_due_reminders(session, utc_now())


@app.periodic(cron="0 * * * *")
@app.task(
    name="capabilities.fill_department_defaults", queueing_lock="department_defaults"
)
def fill_defaults(timestamp: int) -> None:  # noqa: ARG001
    with Session(engine) as session:
        org_ids = session.exec(
            select(Organization.id).order_by(col(Organization.id))
        ).all()
    for org_id in org_ids:
        try:
            tenant_task(org_id, fill_department_defaults)
        except Exception as exc:
            logger.error(
                "Department defaults failed for org %s (%s)",
                org_id,
                type(exc).__name__,
            )


@app.periodic(cron="0 * * * *")
@app.task(name="admin.dispatch_todos", queueing_lock="admin_dispatch_todos")
def dispatch_admin_digest(timestamp: int) -> None:
    from datetime import UTC, datetime

    with Session(engine) as session:
        dispatch_admin_todos(session, datetime.fromtimestamp(timestamp, UTC))


def _run_collab_per_org(
    fn: Callable[[Session, UUID], object], *, level: int, label: str
) -> None:
    with Session(engine) as session:
        org_ids = session.exec(
            select(Organization.id).order_by(col(Organization.id))
        ).all()
    for org_id in org_ids:
        with Session(engine) as session:
            try:
                fn(session, org_id)
                session.commit()
            except Exception as exc:
                session.rollback()
                logger.log(
                    level,
                    "%s failed for org %s (%s)",
                    label,
                    org_id,
                    type(exc).__name__,
                )


@app.periodic(cron="*/5 * * * *")
@app.task(name="collab.expire_patches", queueing_lock="collab_expire_patches")
def expire_collab_patches(timestamp: int) -> None:  # noqa: ARG001
    _run_collab_per_org(
        lambda session, org_id: expire_patches(session, org_id=org_id),
        level=logging.ERROR,
        label="Collab patch expiration",
    )


@app.periodic(cron="0 0 * * *")
@app.task(name="collab.refresh_tracking", queueing_lock="collab_refresh_tracking")
def refresh_collab_tracking(timestamp: int) -> None:  # noqa: ARG001
    _run_collab_per_org(
        lambda session, org_id: refresh_tracking_for_org(session, org_id),
        level=logging.WARNING,
        label="Daily collab tracking refresh",
    )


@app.task(name="collab.evaluate_rt_feedback")
def evaluate_collab_rt_feedback(
    org_id: str,
    trigger_kind: str,
    employee_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    try:
        oid, eid = UUID(org_id), UUID(employee_id) if employee_id else None
    except ValueError as exc:
        logger.warning("Invalid UUID for RT feedback (%s)", type(exc).__name__)
        return
    with Session(engine) as session:
        try:
            evaluate_rt_feedback_for_org(
                session,
                oid,
                trigger_kind=trigger_kind,
                employee_id=eid,
                payload=payload,
            )
            session.commit()
        except Exception as exc:
            session.rollback()
            logger.warning("RT feedback failed org=%s (%s)", org_id, type(exc).__name__)
