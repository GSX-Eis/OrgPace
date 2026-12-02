from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.capacity.common import CapacityForbidden
from app.domains.capacity.schemas import CapacityInput, WorkloadRequestInput
from app.domains.capacity.settings import require_enabled
from app.domains.capacity.workload import get_my_workload, request_workload_change
from app.domains.employee_tools import EmployeeTool
from app.domains.org.models import Department
from app.domains.org.schemas import DepartmentPublic, DepartmentsPublic


def list_capacity_departments(
    principal: Principal, session: Session
) -> DepartmentsPublic:
    require_enabled(principal, session)
    if principal.user_id is None:
        raise CapacityForbidden()
    rows = session.exec(
        select(Department)
        .where(Department.org_id == principal.org_id)
        .order_by(Department.name, col(Department.id))
    ).all()
    return DepartmentsPublic(
        data=[DepartmentPublic.model_validate(d) for d in rows], count=len(rows)
    )


CAPACITY_TOOLS = (
    EmployeeTool(
        "list_capacity_departments",
        "列出企业部门名称和层级",
        CapacityInput,
        list_capacity_departments,
    ),
    EmployeeTool(
        "get_my_workload",
        "查看我的 Jira 参考值和经理确认负荷",
        CapacityInput,
        get_my_workload,
    ),
    EmployeeTool(
        "request_workload_change",
        "申请调整本人指定周范围的平台外工作占比，周一开始，最多26周，等待经理审批",
        WorkloadRequestInput,
        request_workload_change,
        True,
    ),
)
