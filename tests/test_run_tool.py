"""Tests for run_tool: it returns (text, is_error)."""

import json

from lessons.lesson3_agent_loop import run_tool


def test_known_order_returns_json_and_no_error():
    res = run_tool("get_order_status", {"order_id": "T-1002"})
    assert not res[1]  # is_error is False
    assert json.loads(res[0])["status"] == "shipped"


def test_unknown_order_is_data_not_an_exception():
    res = run_tool("get_order_status", {"order_id": "T-9999"})
    assert not res[1]  # is_error is False


def test_unknown_tool_name_is_an_error():
    res = run_tool("get_nonexistent_tool", {"order_id": "T-1002"})
    assert res[1]  # is_error is True


def test_wrong_argument_type_is_an_error():
    res = run_tool("get_order_status", {"order_id": 5})
    assert res[1]  # is_error is True


def test_missing_argument_is_an_error():
    res = run_tool("get_order_status", {})
    assert res[1]  # is_error is True
