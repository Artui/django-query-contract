from __future__ import annotations

import warnings
from collections.abc import Generator, Iterable
from typing import Any

import pytest
from django.conf import settings
from django.db import connections
from pluggy import Result

from django_query_contract.analysis.find_n_plus_one import find_n_plus_one
from django_query_contract.capture.plan_capture import PlanCapture
from django_query_contract.capture.query_capture import QueryCapture
from django_query_contract.capture.query_log_ceiling_warning import QueryLogCeilingWarning
from django_query_contract.reporting.format_capture_report import format_capture_report
from django_query_contract.reporting.format_n_plus_one_summary import format_n_plus_one_summary
from django_query_contract.reporting.format_query_plans import format_query_plans
from django_query_contract.types.n_plus_one import NPlusOne
from django_query_contract.utils import DEFAULT_STACK_DEPTH

_CAPTURE_KEY = pytest.StashKey[QueryCapture]()

# The plan capture a test asked for through the ``query_plans`` fixture, so the
# report hook can put its findings under a failure. A second key rather than
# reusing the one above, because the two capture different windows: the hook's
# capture is the call phase, and a fixture's is everything set up after it.
_PLAN_KEY = pytest.StashKey[PlanCapture]()

# Findings gathered across the whole run, keyed by node id, for the end-of-run
# listing. On the config rather than in a module-level variable: the run owns
# them, and a module global would be shared by two sessions in one interpreter
# and survive into the next.
_FINDINGS_KEY = pytest.StashKey[dict[str, tuple[NPlusOne, ...]]]()

# What pytest prints above the failure section, as
# ``---- django-query-contract ----``, and above the end-of-run listing. One
# name for both, so a reader meets the package under the same heading twice.
_SECTION_NAME = "django-query-contract"

# The plan block is its own section rather than more lines in the one above,
# because the two describe different windows and a reader has to be able to tell
# which capture a statement came from.
_PLAN_SECTION_NAME = "django-query-contract plans"


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the on/off switch and the stack-depth knob."""
    parser.addini(
        "query_contract",
        "Capture queries around every test, so a failed query-count assertion "
        "can be diagnosed and a block above Django's query-log ceiling can be reported.",
        type="bool",
        default=True,
    )
    parser.addini(
        "query_contract_stack_depth",
        "How many call-stack frames to keep per captured query.",
        default=str(DEFAULT_STACK_DEPTH),
    )
    group = parser.getgroup("django-query-contract")
    group.addoption(
        "--no-query-contract",
        action="store_true",
        default=False,
        help="Turn capture off for this run without editing the ini file.",
    )
    group.addoption(
        "--n-plus-one",
        action="store_true",
        default=False,
        help="List every N+1 found, worst first, at the end of the run. Changes no "
        "outcome. Needs capture, so it reports nothing under --no-query-contract.",
    )


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, Result[Any], None]:
    """Start each test from an empty query log, so no test is charged another's."""
    if _enabled(item.config) and settings.configured:
        _reset_query_logs()
    yield


def _reset_query_logs() -> None:
    """Empty ``queries_log`` on every configured connection."""
    for alias in connections:
        connections[alias].queries_log.clear()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, Result[Any], None]:
    """Capture around the test body, and say so when the block outran the log."""
    if not _enabled(item.config) or not settings.configured:
        yield
        return

    capture = QueryCapture(stack_depth=_stack_depth(item.config))
    item.stash[_CAPTURE_KEY] = capture
    with capture:
        yield
    if item.config.getoption("--n-plus-one"):
        collected = item.config.stash.setdefault(_FINDINGS_KEY, {})
        findings = find_n_plus_one(capture)
        if findings:
            collected[item.nodeid] = findings
    for ceiling in capture.exceeded_ceilings:
        warnings.warn(
            f"{item.nodeid}: {ceiling.executions} statements ran on connection "
            f"'{ceiling.alias}', but connection.queries_log holds at most {ceiling.limit} "
            f"and already held {ceiling.log_length_at_enter}. A query count taken from it "
            f"-- which is what assertNumQueries and django_assert_num_queries both do -- "
            f"reports {ceiling.visible} for this block.",
            QueryLogCeilingWarning,
            stacklevel=1,
        )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, Result[Any], None]:
    """Attach the diagnosis under a failed test."""
    outcome = yield
    report = outcome.get_result()
    if report.when != "call":
        return
    capture = item.stash.get(_CAPTURE_KEY, None)
    if capture is not None:
        del item.stash[_CAPTURE_KEY]
    plans = item.stash.get(_PLAN_KEY, None)
    if plans is not None:
        del item.stash[_PLAN_KEY]
    if not report.failed:
        return
    if capture is not None:
        text = format_capture_report(capture)
        if text:
            report.sections.append((_SECTION_NAME, text))
    if plans is not None:
        planned = format_query_plans(plans)
        if planned:
            report.sections.append((_PLAN_SECTION_NAME, planned))


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Print the run's N+1 findings, when somebody asked for them."""
    collected = terminalreporter.config.stash.get(_FINDINGS_KEY, None)
    if collected is None:
        return
    terminalreporter.write_sep("=", _SECTION_NAME)
    terminalreporter.write_line(format_n_plus_one_summary(collected))


def _query_plan_connections() -> str | Iterable[str] | None:
    """The connections ``query_plans`` captures: ``None`` is all of them. Override to name one."""
    return None


query_plan_connections = pytest.fixture(name="query_plan_connections")(_query_plan_connections)


def _query_plans(
    request: Any, query_plan_connections: str | Iterable[str] | None
) -> Generator[PlanCapture, None, None]:
    """Capture query plans around this test, or skip it where the database has none to give."""
    capture = PlanCapture(using=query_plan_connections, stack_depth=_stack_depth(request.config))
    refusal = capture.refusal()
    if refusal is not None:
        pytest.skip(refusal)
    request.node.stash[_PLAN_KEY] = capture
    with capture:
        yield capture


query_plans = pytest.fixture(name="query_plans")(_query_plans)


def _enabled(config: pytest.Config) -> bool:
    """Whether to capture at all: the ini says normally, the flag says today."""
    if config.getoption("--no-query-contract"):
        return False
    return bool(config.getini("query_contract"))


def _stack_depth(config: pytest.Config) -> int:
    """The configured frame budget per query."""
    return int(config.getini("query_contract_stack_depth"))
