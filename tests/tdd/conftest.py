"""Shared test fixtures: close the browser/MCP session after each test."""

import pytest

import doubles


@pytest.fixture(autouse=True)
def _isolated_session():
    yield
    doubles.close_session()
