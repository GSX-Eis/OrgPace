from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.base import utc_now
from app.domains.capability.models import CapabilityProposal, ProposalStatus
from app.domains.change_request.handover import hand_over
from app.domains.change_request.models import ProfileChangeRequest, RequestStatus
from app.domains.collab.models import CollabGoal, GoalStatus
from app.domains.drafting.service import read_progress
from app.domains.drafting.settings import read_settings
from app.domains.im.models import ImNotification, ImSetting
from app.domains.model.models import ModelSetting
from app.domains.org.models import Department, Employee, EmploymentStatus
from app.domains.org.timezone import read_timezone
from app.domains.review.appeal import list_disputes
from app.domains.setup.wizard import read_setup
from app.domains.source.identities import list_identities
from app.domains.source.models import SourceConnection, SyncRun
from app.i18n import tr
from app.worker.health import WORKER_FIX_STEPS, heartbeat_summary, is_fresh
from app.worker.models import WorkerHeartbeat

REVIEW_BACKLOG_DAYS = 7


class StatusCard(BaseModel):
    key: Literal["feishu", "model", "sync", "drafting", "worker"]
    level: Literal["ok", "warn", "error", "off"]
    title: str
    summary: str
    fix_steps: list[str]
    page: str
    assistant_prompt: str


TodoKind = Literal[
    "appeals",
    "initial_overdue",
    "review_backlog",
    "unmatched_identities",
    "sync_failed",
    "setup_step",
    "setup_skipped",
    "capability_proposals",
]


class SetupTodoStep(BaseModel):
    title: str
    page: str
    assistant_prompt: str


class AdminTodo(BaseModel):
    kind: TodoKind
    count: int = Field(ge=1)
    title: str
    oldest_at: datetime | None
    page: str
    assistant_prompt: str
    steps: list[SetupTodoStep] = Field(default_factory=list)


class AdminOverviewPublic(BaseModel):
    status_cards: list[StatusCard]
    todos: list[AdminTodo]


class PolicyImpactPublic(BaseModel):
    active_employees_count: int = Field(ge=0)
    department_count: int = Field(ge=0)
    department_depth: int = Field(ge=0)
    active_projects_count: int = Field(ge=0)


def _department_tree_depth(rows: list[tuple[UUID, UUID | None]]) -> int:
    parents = dict(rows)
    depths: dict[UUID, int] = {}
    for dept_id in parents:
        path: list[UUID] = []
        curr: UUID | None = dept_id
        seen: set[UUID] = set()
        while (
            curr is not None
            and curr in parents
            and curr not in seen
            and curr not in depths
        ):
            seen.add(curr)
            path.append(curr)
            curr = parents[curr]
        base = depths.get(curr, 0) if curr is not None else 0
        for idx, node in enumerate(reversed(path), start=1):
            depths[node] = base + idx
    return max(depths.values(), default=0)


def read_policy_impact(session: Session, principal: Principal) -> PolicyImpactPublic:
    org_id = principal.org_id
    employees = session.exec(
        select(func.count())
        .select_from(Employee)
        .where(
            Employee.org_id == org_id,
            Employee.employment_status == EmploymentStatus.ACTIVE,
        )
    ).one()
    dept_rows = list(
        session.exec(
            select(Department.id, Department.parent_department_id).where(
                Department.org_id == org_id
            )
        ).all()
    )
    projects = session.exec(
        select(func.count())
        .select_from(CollabGoal)
        .where(CollabGoal.org_id == org_id, CollabGoal.status == GoalStatus.ACTIVE)
    ).one()
    return PolicyImpactPublic(
        active_employees_count=employees,
        department_count=len(dept_rows),
        department_depth=_department_tree_depth(dept_rows),
        active_projects_count=projects,
    )


def build_overview(session: Session, principal: Principal) -> AdminOverviewPublic:
    org_id, now = principal.org_id, utc_now()
    timezone = ZoneInfo(read_timezone(session, org_id).timezone)
    feishu = StatusCard(
        level="ok",
        fix_steps=[],
        key="feishu",
        title=tr("飞书"),
        summary=tr("已开启"),
        page="/admin/data-ai?tab=im",
        assistant_prompt=tr("帮我检查飞书连接"),
    )
    im = session.get(ImSetting, (org_id, "feishu"))
    failed_notifications = session.exec(
        select(func.count())
        .select_from(ImNotification)
        .where(
            ImNotification.org_id == org_id,
            ImNotification.platform == "feishu",
            ImNotification.status == "failed",
            ImNotification.created_at >= now - timedelta(hours=24),
        )
    ).one()
    if im is None or not im.enabled:
        feishu.level, feishu.summary = "off", tr("尚未开启")
    elif failed_notifications:
        feishu.level, feishu.summary = (
            "warn",
            tr("最近 24 小时有 {count} 条通知发送失败", count=failed_notifications),
        )
        feishu.fix_steps = [tr("打开飞书设置，检查连接和应用权限，再测试连接。")]

    model = StatusCard(
        level="ok",
        fix_steps=[],
        key="model",
        title=tr("AI 模型"),
        summary=tr("已启用"),
        page="/admin/data-ai?tab=model",
        assistant_prompt=tr("帮我检查模型和额度"),
    )
    setting = session.get(ModelSetting, org_id)
    # shortcut: 模型测试结果没有保存，模型配错要等起草失败才在「自动起草」卡显示；需要时在测试接口记审计后再接上
    if setting is None or not setting.enabled:
        model.level, model.summary = (
            "error",
            tr("尚未启用模型，自动起草与 AI 助手暂不可用"),
        )
        model.fix_steps = [tr("打开模型设置，填写并启用模型，再测试连接。")]
    elif setting.paused_until and setting.paused_until > now:
        model.level = "warn"
        model.summary = tr(
            "已暂停：{reason}；预计 {resume_at} 恢复",
            reason=setting.pause_reason or tr("额度暂不可用"),
            resume_at=f"{setting.paused_until.astimezone(timezone):%Y-%m-%d %H:%M}",
        )
        model.fix_steps = [tr("检查模型额度，或等到恢复时间后再试。")]

    sync = StatusCard(
        level="ok",
        fix_steps=[],
        key="sync",
        title=tr("数据同步"),
        summary=tr("尚未开始同步"),
        page="/admin/data-ai?tab=sources",
        assistant_prompt=tr("帮我检查数据同步"),
    )
    connections = session.exec(
        select(SourceConnection.id).where(SourceConnection.org_id == org_id)
    ).all()
    latest_runs = session.exec(
        select(SyncRun)
        .where(SyncRun.org_id == org_id)
        .distinct(col(SyncRun.connection_id))
        .order_by(
            col(SyncRun.connection_id),
            col(SyncRun.created_at).desc(),
            col(SyncRun.id).desc(),
        )
    ).all()
    failed_runs = [run for run in latest_runs if run.status == "failed"]
    latest = max(latest_runs, key=lambda run: (run.created_at, run.id), default=None)
    if not connections:
        sync.level, sync.summary = "off", tr("还没有数据来源")
    elif latest:
        if latest.status == "failed":
            sync.level, sync.summary = "error", tr("最近一次同步失败")
            sync.fix_steps = [tr("打开数据来源，检查连接或导入文件，再重试同步。")]
        elif latest.status in ("queued", "running"):
            sync.summary = tr("正在同步")
        elif latest.finished_at:
            sync.summary = tr(
                "最近同步：{finished_at}",
                finished_at=f"{latest.finished_at.astimezone(timezone):%Y-%m-%d %H:%M}",
            )

    progress = read_progress(session, org_id)
    drafting = StatusCard(
        level="ok",
        fix_steps=[],
        key="drafting",
        title=tr("自动起草"),
        summary=tr("起草运行正常"),
        page="/admin/data-ai?tab=model",
        assistant_prompt=tr("帮我检查自动起草"),
    )
    if not read_settings(session, org_id).enabled:
        drafting.level, drafting.summary = "off", tr("自动起草尚未开启")
        drafting.assistant_prompt = tr("帮我打开自动起草")
    elif progress.mode == "none":
        drafting.level, drafting.summary = "off", tr("自动起草已打开，模型尚未启用")
        drafting.assistant_prompt = tr("帮我检查模型和额度")
    elif progress.paused_until and progress.paused_until > now:
        drafting.level, drafting.summary = (
            "warn",
            tr(
                "起草已暂停，预计 {resume_at} 恢复",
                resume_at=f"{progress.paused_until.astimezone(timezone):%Y-%m-%d %H:%M}",
            ),
        )
        drafting.fix_steps = [tr("检查模型设置和额度，恢复后再起草。")]
    elif progress.failed:
        drafting.level, drafting.summary = (
            "error",
            tr("有 {count} 人起草失败", count=len(progress.failed)),
        )
        drafting.fix_steps = [tr("打开起草进度查看失败情况，再重试失败员工。")]

    todos: list[AdminTodo] = []

    def add(
        kind: TodoKind,
        count: int,
        title: str,
        page: str,
        prompt: str,
        oldest_at: datetime | None = None,
    ) -> None:
        if count:
            todos.append(
                AdminTodo(
                    kind=kind,
                    count=count,
                    title=title,
                    page=page,
                    assistant_prompt=prompt,
                    oldest_at=oldest_at,
                )
            )

    proposal_count = session.exec(
        select(func.count())
        .select_from(CapabilityProposal)
        .where(
            CapabilityProposal.org_id == org_id,
            CapabilityProposal.status == ProposalStatus.OPEN,
        )
    ).one()
    add(
        "capability_proposals",
        proposal_count,
        tr("{count} 条新增能力建议", count=proposal_count),
        "/admin/rules?tab=dictionary#dictionary-editor",
        tr("帮我查看新增能力建议"),
    )
    disputes = list_disputes(principal, session)
    add(
        "appeals",
        len(disputes),
        tr("{count} 个争议待处理", count=len(disputes)),
        "/employees?filter=appeals",
        tr("帮我处理争议"),
        min((a.created_at for a in disputes), default=None),
    )
    overdue = hand_over(session, principal, confirm=False)
    add(
        "initial_overdue",
        overdue,
        tr("{count} 人的初始画像超期未确认", count=overdue),
        drafting.page,
        tr("帮我处理超期未确认的初始画像"),
    )
    backlog, oldest = session.exec(
        select(func.count(), func.min(ProfileChangeRequest.submitted_at)).where(
            ProfileChangeRequest.org_id == org_id,
            ProfileChangeRequest.status == RequestStatus.PENDING_REVIEW,
            col(ProfileChangeRequest.submitted_at)
            < now - timedelta(days=REVIEW_BACKLOG_DAYS),
        )
    ).one()
    add(
        "review_backlog",
        backlog,
        tr(
            "{count} 个请求等待审批超过 {days} 天",
            count=backlog,
            days=REVIEW_BACKLOG_DAYS,
        ),
        "/admin/rules?tab=approval",
        tr("帮我查看审批积压"),
        oldest,
    )
    unmatched = list_identities(
        session, org_id, status="unlinked", source=None, q=None, skip=0, limit=1
    ).count
    add(
        "unmatched_identities",
        unmatched,
        tr("{count} 个工作账号还没有匹配员工", count=unmatched),
        "/employees?filter=identities",
        tr("帮我匹配工作账号"),
    )
    add(
        "sync_failed",
        len(failed_runs),
        tr("{count} 个数据来源同步失败", count=len(failed_runs)),
        sync.page,
        tr("帮我检查同步失败"),
        min((r.finished_at or r.created_at for r in failed_runs), default=None),
    )
    setup = read_setup(session, org_id)
    steps = [s for s in setup.steps if s.status == "pending"]
    titles = tr("、").join(s.title for s in steps[:2]) + ("…" if len(steps) > 2 else "")
    add(
        "setup_step",
        len(steps),
        tr("还有 {count} 步首次设置没完成：{titles}", count=len(steps), titles=titles),
        "/onboarding",
        tr("帮我完成首次设置"),
    )
    pages = {
        "model": "/admin/data-ai?tab=model",
        "capabilities": "/admin/rules?tab=dictionary",
        "roster": "/employees",
        "accounts": "/admin/people?tab=accounts",
        "approval_policy": "/admin/rules?tab=approval",
        "sources": "/admin/data-ai?tab=sources",
        "identities": "/employees?filter=identities",
    }
    skipped = [
        SetupTodoStep(
            title=s.title,
            page=pages.get(s.key, "/admin/assistant"),
            assistant_prompt=tr("帮我继续暂缓的设置：{titles}", titles=s.title),
        )
        for s in setup.steps
        if s.status == "skipped"
    ]
    if skipped:
        titles = tr("、").join(s.title for s in skipped)
        todos.append(
            AdminTodo(
                kind="setup_skipped",
                count=len(skipped),
                title=tr(
                    "有 {count} 步首次设置暂缓了：{titles}",
                    count=len(skipped),
                    titles=titles,
                ),
                oldest_at=None,
                page="/admin/assistant",
                assistant_prompt=tr("帮我继续暂缓的设置：{titles}", titles=titles),
                steps=skipped,
            )
        )
    heartbeat = session.get(WorkerHeartbeat, 1, populate_existing=True)
    beat_at = heartbeat.beat_at if heartbeat else None
    healthy = is_fresh(beat_at, now)
    worker = StatusCard(
        key="worker",
        level="ok" if healthy else "error",
        title=tr("后台任务"),
        summary=heartbeat_summary(beat_at, now),
        fix_steps=[] if healthy else [tr(s) for s in WORKER_FIX_STEPS],
        page="/admin/assistant",
        assistant_prompt=tr("帮我检查后台任务心跳，并说明如何联系部署维护人员处理"),
    )
    return AdminOverviewPublic(
        status_cards=[feishu, model, sync, drafting, worker], todos=todos
    )
