import os
import re
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest
from _pytest.mark.expression import Expression
from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url
from xdist.workermanage import WorkerController

from tests.api.routes.conftest import (  # Phase 5 Batch 5a retirement boundary
    _legacy_write_phase5a_override as _legacy_write_phase5a_override,
)

DATABASES = pytest.StashKey[ExitStack]()
SHARED_TEMPLATE = pytest.StashKey[str]()
NO_DB_DATABASE_URL = "postgresql://no-db:no-db@127.0.0.1:1/no_db_mode"
NO_DB_ENV_OVERRIDES: dict[str, str] = {
    "DATABASE_URL": NO_DB_DATABASE_URL,
    "FASTAPI_ENV": "development",
    "PROJECT_NAME": "OrgPace No-DB Unit Tests",
    "SECRET_KEY": "no-db-unit-test-secret",
    "PI_SERVICE_TOKEN": "no-db-unit-test-token",
    "FIRST_SUPERUSER": "no-db@example.com",
    "FIRST_SUPERUSER_PASSWORD": "no-db-unit-test-password",
}


_MarkAtom = tuple[str, tuple[tuple[str, str | int | bool | None], ...]]


def _is_markexpr_satisfiable(
    expr: Expression,
    *,
    unit_present: bool,
    max_evals: int = 256,
) -> bool | None:
    evals = 0

    def search(assignment: dict[_MarkAtom, bool]) -> bool | None:
        nonlocal evals
        if evals >= max_evals:
            return None
        evals += 1
        next_atom: _MarkAtom | None = None

        def matcher(name: str, /, **kwargs: str | int | bool | None) -> bool:
            nonlocal next_atom
            if name == "unit":
                if not unit_present:
                    return False
                if not kwargs:
                    return True
            atom: _MarkAtom = (name, tuple(sorted(kwargs.items())))
            if atom in assignment:
                return assignment[atom]
            if next_atom is None:
                next_atom = atom
            return False

        matched = expr.evaluate(matcher)
        if next_atom is None:
            return matched
        for branch in (False, True):
            res = search({**assignment, next_atom: branch})
            if res is None:
                return None
            if res:
                return True
        return False

    return search({})


def _markexpr_selects_only_unit(markexpr: str) -> bool:
    if not markexpr.strip():
        return False
    try:
        expr = Expression.compile(markexpr)
    except SyntaxError, pytest.UsageError:
        return False
    # Never match an item without @pytest.mark.unit, and stay satisfiable for unit items.
    return (
        _is_markexpr_satisfiable(expr, unit_present=False) is False
        and _is_markexpr_satisfiable(expr, unit_present=True) is True
    )


def _no_db_mode(config: pytest.Config | None = None) -> bool:
    if os.environ.get("PYTEST_NO_DB", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if config is None:
        return False
    markexpr = getattr(getattr(config, "option", None), "markexpr", "")
    return isinstance(markexpr, str) and _markexpr_selects_only_unit(markexpr)


def _enforce_no_db_env() -> None:
    # Override even existing .env or shell DATABASE_URL so no-DB runs never touch a live DB.
    os.environ.update(NO_DB_ENV_OVERRIDES)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    if _no_db_mode(config):
        _enforce_no_db_env()


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    if not _no_db_mode(config):
        return
    if not items:
        raise pytest.UsageError(
            "No-DB mode (PYTEST_NO_DB=1 or -m unit) selected 0 tests; run with @pytest.mark.unit tests (e.g. -m unit)."
        )
    non_unit = [
        item.nodeid for item in items if item.get_closest_marker("unit") is None
    ]
    if non_unit:
        sample = ", ".join(non_unit[:5])
        raise pytest.UsageError(
            f"No-DB mode (PYTEST_NO_DB=1 or -m unit) forbids running non-unit tests without an isolated database ({len(non_unit)} selected, e.g. {sample})."
        )


def _database_url() -> URL:
    env = dotenv_values(Path(__file__).resolve().parents[2] / ".env")
    return make_url(os.environ.get("DATABASE_URL") or env["DATABASE_URL"]).set(
        drivername="postgresql+psycopg"
    )


def _shared_template_mode() -> bool:
    return os.environ.get("PYTEST_SHARED_TEMPLATE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _create_template(stack: ExitStack, url: URL) -> str:
    from tests.utils.migrations import (
        ensure_shared_template,
        isolated_database,
        migrate,
        record_db_metric,
        run_scoped_db_name,
    )

    if _shared_template_mode():
        return ensure_shared_template(url, lease_stack=stack)

    started = time.monotonic()
    template = (
        run_scoped_db_name("tpl")
        if os.environ.get("PYTEST_DB_PREFIX", "").strip()
        else f"migration_template_{uuid4().hex}"
    )
    engine = stack.enter_context(isolated_database(url, template))
    migrate(engine, "upgrade", "head")
    engine.dispose()
    record_db_metric("template", time.monotonic() - started)
    return template


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: WorkerController) -> None:
    if _no_db_mode(node.config):
        return
    config = node.config
    template = config.stash.get(SHARED_TEMPLATE, None)
    if template is None:
        with ExitStack() as stack:
            template = _create_template(stack, _database_url())
            config.stash[SHARED_TEMPLATE] = template
            config.add_cleanup(stack.pop_all().close)
    node.workerinput["migration_template"] = template


@pytest.hookimpl(trylast=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    if _no_db_mode(session.config):
        _enforce_no_db_env()
        return
    # pytest-cov starts worker coverage in sessionstart, before application imports.
    config = session.config
    if config.getoption("numprocesses", default=0) and not hasattr(
        config, "workerinput"
    ):
        return

    from tests.utils.migrations import (
        MIGRATION_TEMPLATE,
        isolated_database,
        run_scoped_db_name,
    )

    with ExitStack() as stack:
        url = _database_url()
        raw_worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
        worker = re.sub(r"[^A-Za-z0-9_]", "_", raw_worker)[:9] or "main"
        database = run_scoped_db_name(worker, fallback_prefix=url.database or "app")
        patch = stack.enter_context(pytest.MonkeyPatch.context())
        # Configure before importing any app module, including Alembic's model imports.
        patch.setenv(
            "DATABASE_URL",
            url.set(database=database).render_as_string(hide_password=False),
        )
        template = (
            config.workerinput["migration_template"]
            if hasattr(config, "workerinput")
            else _create_template(stack, url)
        )
        stack.enter_context(isolated_database(url, database, template=template))
        config.stash[MIGRATION_TEMPLATE] = template
        config.pluginmanager.import_plugin("tests.fixtures")
        from app.core.db import engine

        stack.callback(engine.dispose)
        config.stash[DATABASES] = stack.pop_all()
        config.add_cleanup(config.stash[DATABASES].close)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    # xdist may terminate workers after workerfinished, before config cleanup runs.
    if databases := session.config.stash.get(DATABASES, None):
        databases.close()


# Phase 5 Batch 5a retirement boundary — remove together with legacy capacity/planning modules
_PHASE5A_LEGACY_BOT_TOOLS_TEST_FILES: frozenset[str] = frozenset(
    {
        "test_e52_cross_dept_backend.py",
        "test_m6_capacity_assistant.py",
        "test_m6_capacity_assistant_reply.py",
        "test_m6_capacity_disabled_assistant.py",
        "test_m62_no_bands_for_a.py",
        "test_m62_small_sample.py",
        "test_m7_reply_load_words.py",
        "test_m8_coordination_cards.py",
        "test_m8_coordination_entries.py",
        "test_m8_employee_session_visibility.py",
        "test_m8_in_turn_visibility.py",
        "test_m8_session_scope.py",
        "test_m8_tool_errors.py",
        "test_m82_assistant_copy.py",
        "test_m82_plan_proposal_limits.py",
        "test_m9_borrow.py",
        "test_m9_coordination_read_privacy.py",
        "test_m9_proposal_entries.py",
        "test_m9_session_reads.py",
        "test_m9_validator_fallback.py",
        "test_m10_project_draft.py",
        "test_m10_reject_reasons.py",
        "test_m11_backend_extensions.py",
        "test_nere750_coordination_contract.py",
        "test_nere750_coordination_failures.py",
        "test_coordination_eval.py",
    }
)


_PHASE5A_LEGACY_MCP_TOOLS_TEST_FILES: frozenset[str] = frozenset(
    {
        "test_m6_capacity_mcp.py",
        "test_m7_reply_load_words.py",
        "test_m8_coordination_entries.py",
        "test_m9_borrow.py",
        "test_m9_proposal_entries.py",
        "test_m10_reject_reasons.py",
    }
)


@pytest.fixture(autouse=True)
def _phase5a_legacy_bot_tools_compat(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 5 Batch 5a retirement boundary — remove together with legacy capacity/planning modules."""
    name = Path(request.path).name
    if name in _PHASE5A_LEGACY_BOT_TOOLS_TEST_FILES:
        from app.domains.bot import project_drafts as bot_project_drafts
        from app.domains.bot import prompts as bot_prompts
        from app.domains.bot import tools as bot_tools
        from app.domains.capacity import assistant as capacity_assistant

        monkeypatch.setattr(bot_tools, "_PHASE5A_LEGACY_BOT_TOOLS_TEST_COMPAT", True)
        monkeypatch.setattr(bot_prompts, "_PHASE5A_LEGACY_BOT_TOOLS_TEST_COMPAT", True)
        monkeypatch.setattr(
            capacity_assistant, "_PHASE5A_LEGACY_CARD_TEST_COMPAT", True
        )
        if name == "test_m10_project_draft.py":
            monkeypatch.setattr(
                bot_project_drafts, "_PHASE5A_LEGACY_PROJECT_DRAFT_TEST_COMPAT", True
            )
    if name in _PHASE5A_LEGACY_MCP_TOOLS_TEST_FILES:
        from app.mcp import server as mcp_server

        monkeypatch.setattr(mcp_server, "_PHASE5A_LEGACY_MCP_TOOLS_TEST_COMPAT", True)
