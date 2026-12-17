"""Keep capacity independent from profile publication and ingestion."""

import ast
from graphlib import TopologicalSorter
from pathlib import Path

import pytest
from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table
from sqlmodel import SQLModel

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[1] / "app"
ENTRYPOINTS = {
    "api/main.py",
    "api/routes/capacity.py",
    "api/routes/capacity_forecast.py",
    "api/routes/capacity_workload.py",
    "api/routes/private.py",
    "domains/__init__.py",
    "mcp/server.py",
}
FORBIDDEN = {"profile", "evidence", "drafting", "source", "review", "change_request"}
EXCEPTIONS = {
    "app.domains.review.routing",
    "app.domains.change_request.schemas",
    "app.domains.source.models",
}
COLLAB_CAPACITY_ALLOWED = tuple(
    f"app.domains.capacity.{m}"
    for m in ("models", "calendar", "workload_weeks", "settings", "forecast")
)
ADMIN_ASSISTANT_RULES_CAPACITY_ALLOWED = frozenset(
    {
        "app.domains.capacity.settings",
        "app.domains.capacity.schemas.CapacitySettingsInput",
    }
)


def _is_collab_allowed(m: str) -> bool:
    return any(m == a or m.startswith(f"{a}.") for a in COLLAB_CAPACITY_ALLOWED)


def imports(path: Path, relative: str) -> list[str]:
    modules = []
    package = ["app", *Path(relative).parts[:-1]]
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = (
                ".".join(package[: len(package) - node.level + 1]) if node.level else ""
            )
            module = ".".join(filter(None, [prefix, node.module]))
            modules.extend(f"{module}.{a.name}" for a in node.names)
    return modules


def violations(root: Path) -> list[str]:
    errors = []
    for path in root.rglob("*.py"):
        relative = path.relative_to(root).as_posix()
        inside = relative.startswith("domains/capacity/")
        collab = relative.startswith("domains/collab/")
        entrypoint = relative in ENTRYPOINTS or relative.startswith(
            ("domains/bot/", "domains/im/")
        )
        for module in imports(path, relative):
            if (
                not inside
                and not entrypoint
                and not (collab and _is_collab_allowed(module))
                and not (
                    relative == "worker/tasks.py"
                    and module == "app.domains.capacity.forecast.refresh_org_forecasts"
                )
                and not (
                    relative == "domains/admin_assistant/rules.py"
                    and module in ADMIN_ASSISTANT_RULES_CAPACITY_ALLOWED
                )
                and (
                    module == "app.domains.capacity"
                    or module.startswith("app.domains.capacity.")
                )
            ):
                errors.append(f"{relative}: {module}")
            if (collab or inside) and module.startswith("app.domains.planning"):
                errors.append(f"{relative}: {module}")
            if (
                inside
                and any(
                    module.startswith(f"app.domains.{name}.")
                    or module == f"app.domains.{name}"
                    for name in FORBIDDEN
                )
                and not any(
                    module == allowed or module.startswith(allowed + ".")
                    for allowed in EXCEPTIONS
                )
            ):
                errors.append(f"{relative}: {module}")
    return errors


def test_capacity_import_boundaries() -> None:
    assert violations(APP) == []


@pytest.mark.parametrize(
    ("relative", "source"),
    [
        ("domains/profile/bad.py", "from app.domains import capacity"),
        ("domains/profile/bad.py", "import app.domains.capacity.workload as workload"),
        (
            "domains/admin_assistant/registry.py",
            "from app.domains.capacity.settings import read_settings",
        ),
        (
            "domains/admin_assistant/rules.py",
            "from app.domains.capacity import workload",
        ),
        (
            "domains/admin_assistant/rules.py",
            "from app.domains.capacity.schemas import WorkloadWeekItem",
        ),
        ("domains/capacity/bad.py", "from app.domains.review import publish"),
        ("domains/capacity/bad.py", "from ..profile.models import ProfileVersion"),
        (
            "domains/capacity/bad.py",
            "import app.domains.source.service",
        ),
        ("domains/capacity/bad.py", "from app.domains import planning"),
        (
            "worker/tasks.py",
            "from app.domains.capacity.forecast import override_forecasts",
        ),
        ("domains/collab/bad.py", "from app.domains import capacity"),
        ("domains/collab/bad.py", "from app.domains.planning import snapshot"),
    ],
)
def test_import_counterexamples(tmp_path: Path, relative: str, source: str) -> None:
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(source)
    assert violations(tmp_path)


def test_collab_capacity_whitelist(tmp_path: Path) -> None:
    path = tmp_path / "domains/collab/good.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from app.domains.capacity.models import CapacitySetting\n"
        "from app.domains.capacity import calendar, workload_weeks, settings, forecast\n"
    )
    assert violations(tmp_path) == []


def test_worker_forecast_entrypoint(tmp_path: Path) -> None:
    path = tmp_path / "worker/tasks.py"
    path.parent.mkdir()
    path.write_text("from app.domains.capacity.forecast import refresh_org_forecasts")
    assert violations(tmp_path) == []
    path.write_text("from app.domains.capacity.forecast import override_forecasts")
    assert violations(tmp_path) == [
        "worker/tasks.py: app.domains.capacity.forecast.override_forecasts"
    ]


def test_admin_assistant_rules_capacity_whitelist(tmp_path: Path) -> None:
    path = tmp_path / "domains/admin_assistant/rules.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from app.domains.capacity import settings as capacity_settings\n"
        "from app.domains.capacity.schemas import CapacitySettingsInput\n"
    )
    assert violations(tmp_path) == []
    path.write_text("from app.domains.capacity import workload\n")
    assert violations(tmp_path) == [
        "domains/admin_assistant/rules.py: app.domains.capacity.workload"
    ]


def foreign_key_violations(metadata: MetaData) -> list[str]:
    errors = []
    for table in metadata.tables.values():
        if not table.name.startswith(("capacity_", "planning_")):
            errors.extend(
                table.name
                for fk in table.foreign_keys
                if fk.column.table.name.startswith("capacity_")
            )
    return errors


def test_profile_tables_do_not_reference_capacity() -> None:
    assert foreign_key_violations(SQLModel.metadata) == []


def test_foreign_key_counterexample() -> None:
    metadata = MetaData()
    Table("capacity_probe", metadata, Column("id", Integer, primary_key=True))
    Table(
        "profile_probe",
        metadata,
        Column("capacity_id", Integer, ForeignKey("capacity_probe.id")),
    )
    assert foreign_key_violations(metadata) == ["profile_probe"]


def test_workload_split_has_no_delayed_cycle_imports_and_keeps_facade() -> None:
    from app.domains.capacity import (
        common,
        workload,
        workload_carry_over,
        workload_requests,
        workload_views,
        workload_weeks,
    )

    capacity_dir = APP / "domains" / "capacity"
    prefix = "app.domains.capacity."
    targets = (
        f"{prefix}workload",
        f"{prefix}forecast",
    )
    checked = [
        capacity_dir / name
        for name in (
            "forecast.py",
            "workload.py",
            "workload_views.py",
            "workload_weeks.py",
            "workload_carry_over.py",
            "workload_requests.py",
        )
    ]
    delayed: list[str] = []
    for path in checked:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Import):
                        for alias in inner.names:
                            if alias.name.startswith(targets):
                                delayed.append(f"{path.name}: {alias.name}")
                    elif isinstance(inner, ast.ImportFrom) and inner.module:
                        if inner.module.startswith(targets):
                            delayed.append(f"{path.name}: {inner.module}")
    assert delayed == []

    # Forbid dynamic __getattr__ / import_module indirection on the workload facade.
    workload_tree = ast.parse((capacity_dir / "workload.py").read_text())
    workload_funcs = {
        n.name for n in workload_tree.body if isinstance(n, ast.FunctionDef)
    }
    assert "__getattr__" not in workload_funcs
    assert "import_module" not in {
        alias.name
        for n in ast.walk(workload_tree)
        if isinstance(n, ast.ImportFrom) and n.module == "importlib"
        for alias in n.names
    }

    # Verify the actual top-level static dependency graph across workload/capacity modules is a strict DAG.
    dag_names = {
        "common",
        "workload",
        "workload_views",
        "workload_weeks",
        "workload_carry_over",
        "workload_requests",
        "forecast",
    }
    dag: dict[str, set[str]] = {}
    for mod_name in dag_names:
        mod_tree = ast.parse((capacity_dir / f"{mod_name}.py").read_text())
        deps: set[str] = set()
        for stmt in mod_tree.body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module:
                if stmt.module == "app.domains.capacity":
                    deps.update(
                        alias.name for alias in stmt.names if alias.name in dag_names
                    )
                elif stmt.module.startswith(prefix):
                    target = stmt.module.removeprefix(prefix).split(".", 1)[0]
                    if target in dag_names:
                        deps.add(target)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name.startswith(prefix):
                        target = alias.name.removeprefix(prefix).split(".", 1)[0]
                        if target in dag_names:
                            deps.add(target)
        dag[mod_name] = deps
    assert len(list(TopologicalSorter(dag).static_order())) == len(dag_names)

    expected_sources = {
        "AVAILABLE_BELOW": workload_views,
        "WorkloadSegments": workload_views,
        "get_my_workload": workload_views,
        "list_workloads": workload_views,
        "views": workload_views,
        "workload_reviewer_names": workload_views,
        "workload_reviewers": workload_views,
        "workload_segments": workload_views,
        "set_week": workload_weeks,
        "set_weeks": workload_weeks,
        "unavailability_public": workload_weeks,
        "list_unavailability": workload_weeks,
        "register_unavailability": workload_weeks,
        "delete_unavailability": workload_weeks,
        "ReversibleBatch": workload_carry_over,
        "preview_carry_over": workload_carry_over,
        "preview_carry_over_revert": workload_carry_over,
        "commit_carry_over": workload_carry_over,
        "revert_carry_over": workload_carry_over,
        "WorkloadWeekExpired": workload_requests,
        "validate_request_week": workload_requests,
        "request_workload_change": workload_requests,
        "list_workload_requests": workload_requests,
        "decide_workload_request": workload_requests,
        "preview_workload_request": workload_requests,
        "employee": common,
        "notify_employee": common,
        "WORKLOAD_REVIEW_NOTICE": common,
    }
    facade_dict = vars(workload)
    assert set(workload.__all__) == set(expected_sources)
    for name, source_mod in expected_sources.items():
        assert name in facade_dict
        assert facade_dict[name] is getattr(source_mod, name)


def test_assistant_split_has_no_delayed_cycle_imports_and_keeps_facade() -> None:
    from app.domains.capacity import (
        assistant,
        assistant_forecast,
        assistant_workload,
    )

    facade_dict = vars(assistant)
    expected_reexports = {
        "PrepareForecastPolicyInput": assistant_forecast,
        "PrepareForecastEventInput": assistant_forecast,
        "_scope_label": assistant_forecast,
        "get_forecast_config_for_bot": assistant_forecast,
        "check_forecast_policy": assistant_forecast,
        "check_forecast_event": assistant_forecast,
        "check_workload_request": assistant_workload,
        "check_leave": assistant_workload,
        "check_team_workload": assistant_workload,
    }
    for name, source_mod in expected_reexports.items():
        assert name in facade_dict
        assert facade_dict[name] is getattr(source_mod, name)
    for name in ("READS", "WRITES", "PREPARES", "TITLES", "CHECKS", "RESULTS"):
        assert isinstance(facade_dict[name], dict)
    for name in ("definitions", "read_progress", "call", "act"):
        assert callable(facade_dict[name])


def test_capacity_has_zero_internal_delayed_imports_and_strict_dag() -> None:
    capacity_dir = APP / "domains" / "capacity"
    prefix = "app.domains.capacity."
    mod_paths = [p for p in sorted(capacity_dir.glob("*.py")) if p.stem != "__init__"]
    mod_names = {p.stem for p in mod_paths}
    delayed: list[str] = []
    dag: dict[str, set[str]] = {}
    for path in mod_paths:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Import):
                        for alias in inner.names:
                            if alias.name.startswith(prefix):
                                delayed.append(f"{path.name}: {alias.name}")
                    elif isinstance(inner, ast.ImportFrom) and inner.module:
                        if inner.module.startswith(prefix) or (
                            inner.module == "app.domains.capacity"
                        ):
                            delayed.append(f"{path.name}: {inner.module}")
        deps: set[str] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module:
                if stmt.module == "app.domains.capacity":
                    deps.update(
                        alias.name for alias in stmt.names if alias.name in mod_names
                    )
                elif stmt.module.startswith(prefix):
                    target = stmt.module.removeprefix(prefix).split(".", 1)[0]
                    if target in mod_names:
                        deps.add(target)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name.startswith(prefix):
                        target = alias.name.removeprefix(prefix).split(".", 1)[0]
                        if target in mod_names:
                            deps.add(target)
        dag[path.stem] = deps
    assert delayed == []
    assert len(list(TopologicalSorter(dag).static_order())) == len(mod_names)


def test_capacity_routes_split_and_private_playwright_router_gating() -> None:
    from fastapi.routing import APIRoute

    from app.api.routes import (
        capacity,
        capacity_forecast,
        capacity_workload,
        private,
    )

    split_routes = [
        route
        for mod in (
            capacity_workload,
            capacity_forecast,
        )
        for route in mod.router.routes
        if isinstance(route, APIRoute)
    ]
    split_route_names = [route.name for route in split_routes]
    mounted_route_names = [
        route.name for route in capacity.router.routes if isinstance(route, APIRoute)
    ]
    assert split_route_names
    assert len(set(split_route_names)) == len(split_route_names)
    assert set(split_route_names) == set(capacity._LEGACY_ROUTE_ORDER)
    assert mounted_route_names == list(capacity._LEGACY_ROUTE_ORDER)
    assert not hasattr(capacity, "playwright_router")
    assert all(route.tags == ["capacity"] for route in split_routes)
    assert all("legacy-accepted-demands" not in route.path for route in split_routes)
    assert not any(
        isinstance(r, APIRoute) and "legacy-accepted-demands" in r.path
        for r in private.router.routes
    )
    assert private.playwright_router.routes == []
