from __future__ import annotations

from collections import deque

import pytest
from django.conf import settings
from django.db import connection, connections
from django.test import override_settings

from django_query_contract import plugin

# The plugin hooks are only observable from the outside -- a report section and a
# warning attached to somebody else's test run -- so they are tested by running
# pytest inside pytest. There is no way to assert on a report section from the
# run that produced it.
pytest_plugins = ["pytester"]


def pytest_addoption(parser: pytest.Parser, pluginmanager: pytest.PytestPluginManager) -> None:
    """Register the plugin's options without registering its hooks."""
    if any(loaded is plugin for loaded in pluginmanager.get_plugins()):
        return
    plugin.pytest_addoption(parser)


@pytest.fixture
def clean_query_log():
    """Give a test ``connection.queries_log`` empty; every earlier test has written to it."""
    saved_log = connection.queries_log.copy()
    saved_debug = connection.force_debug_cursor
    connection.queries_log.clear()
    try:
        yield connection.queries_log
    finally:
        connection.force_debug_cursor = saved_debug
        connection.queries_log.clear()
        connection.queries_log.extend(saved_log)


@pytest.fixture
def tiny_query_log(clean_query_log):
    """Shrink Django's query log so that a test reaches its ceiling in a few statements."""
    saved_limit = connection.queries_limit
    saved_log = connection.queries_log
    connection.queries_limit = 5
    connection.queries_log = deque(maxlen=5)
    connection.force_debug_cursor = True
    try:
        yield 5
    finally:
        connection.queries_limit = saved_limit
        connection.queries_log = saved_log


@pytest.fixture
def pretend_postgres():
    """An alias that answers ``postgresql`` with no server behind it, so no test database either."""
    databases = {
        **settings.DATABASES,
        "pretend_postgres": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": "django-query-contract-has-no-server-here",
        },
    }
    with override_settings(DATABASES=databases):
        _reset_connection_settings()
        try:
            yield "pretend_postgres"
        finally:
            if hasattr(connections._connections, "pretend_postgres"):
                delattr(connections._connections, "pretend_postgres")
            _reset_connection_settings()


def _reset_connection_settings() -> None:
    """Make ``django.db.connections`` re-read ``settings.DATABASES``."""
    connections._settings = None
    connections.__dict__.pop("settings", None)
