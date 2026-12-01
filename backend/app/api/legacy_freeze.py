from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.i18n import tr


def require_legacy_capacity_writes_unfrozen() -> None:
    """Reject archived legacy capacity/planning write endpoints with 410 Gone."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail={
            "code": "legacy_capacity_write_frozen",
            "message": tr(
                "旧版部门需求协同写入已归档冻结，请前往「协作工作台」发起和确认协作安排。"
            ),
            "migrate_to": "/collab",
        },
    )


LegacyCapacityWritesUnfrozenDep = Annotated[
    None, Depends(require_legacy_capacity_writes_unfrozen)
]
