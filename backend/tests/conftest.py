import os
import re
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest
from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url
from xdist.workermanage import WorkerController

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


_MARKEXPR_TOKEN_RE = re.compile(
    r"\s+|(\(|\)|,|=)|('[^']*'|\"[^\"]*\")|((?:\w|:|\+|-|\.|\[|\]|\\|/)+)"
)


def _tokenize_markexpr(markexpr: str) -> list[tuple[str, str]] | None:
    tokens: list[tuple[str, str]] = []
    pos = 0
    length = len(markexpr)
    while pos < length:
        match = _MARKEXPR_TOKEN_RE.match(markexpr, pos)
        if match is None:
            return None
        pos = match.end()
        punct, string_lit, ident = match.groups()
        if punct:
            kind = {"(": "LPAREN", ")": "RPAREN", ",": "COMMA", "=": "EQUAL"}[punct]
            tokens.append((kind, punct))
        elif string_lit:
            if "\\" in string_lit:
                return None
            tokens.append(("STRING", string_lit))
        elif ident:
            if ident in {"or", "and", "not"}:
                tokens.append((ident.upper(), ident))
            else:
                tokens.append(("IDENT", ident))
    tokens.append(("EOF", ""))
    return tokens


def _eval_markexpr_3val(
    tokens: list[tuple[str, str]],
    *,
    unit_present: bool,
) -> tuple[bool, bool] | None:
    """Evaluate a pytest -m expression under 3-valued logic: (can_be_false, can_be_true)."""
    index = 0

    def peek() -> tuple[str, str]:
        return tokens[index]

    def consume(expected: str | None = None) -> tuple[str, str] | None:
        nonlocal index
        tok = tokens[index]
        if expected is not None and tok[0] != expected:
            return None
        index += 1
        return tok

    def parse_expr() -> tuple[bool, bool] | None:
        left = parse_and()
        if left is None:
            return None
        while peek()[0] == "OR":
            consume("OR")
            right = parse_and()
            if right is None:
                return None
            left = (left[0] and right[0], left[1] or right[1])
        return left

    def parse_and() -> tuple[bool, bool] | None:
        left = parse_not()
        if left is None:
            return None
        while peek()[0] == "AND":
            consume("AND")
            right = parse_not()
            if right is None:
                return None
            left = (left[0] or right[0], left[1] and right[1])
        return left

    def parse_not() -> tuple[bool, bool] | None:
        if peek()[0] == "NOT":
            consume("NOT")
            inner = parse_not()
            return (inner[1], inner[0]) if inner is not None else None
        if peek()[0] == "LPAREN":
            consume("LPAREN")
            inner = parse_expr()
            if inner is None or consume("RPAREN") is None:
                return None
            return inner
        ident_tok = consume("IDENT")
        if ident_tok is None:
            return None
        has_kwargs = False
        if peek()[0] == "LPAREN":
            has_kwargs = True
            consume("LPAREN")
            while True:
                if consume("IDENT") is None or consume("EQUAL") is None:
                    return None
                val_tok = peek()
                if val_tok[0] not in {"STRING", "IDENT"}:
                    return None
                consume()
                if peek()[0] == "COMMA":
                    consume("COMMA")
                    continue
                break
            if consume("RPAREN") is None:
                return None
        if ident_tok[1] == "unit":
            if not unit_present:
                return (True, False)
            return (True, True) if has_kwargs else (False, True)
        return (True, True)

    result = parse_expr()
    if result is None or peek()[0] != "EOF":
        return None
    return result


def _markexpr_selects_only_unit(markexpr: str) -> bool:
    if not markexpr.strip():
        return False
    tokens = _tokenize_markexpr(markexpr)
    if tokens is None:
        return False
    without_unit = _eval_markexpr_3val(tokens, unit_present=False)
    with_unit = _eval_markexpr_3val(tokens, unit_present=True)
    if without_unit is None or with_unit is None:
        return False
    # Never match an item without @pytest.mark.unit, and stay satisfiable for unit items.
    return not without_unit[1] and with_unit[1]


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
