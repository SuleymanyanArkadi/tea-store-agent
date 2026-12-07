"""Your first tests. Run:  uv run pytest -q

run_tool returns (text, is_error). Fill in the bodies; each test is 2-4 lines.
Tip: import it with  from lessons.lesson3_agent_loop import run_tool
"""
import json

from lessons.lesson3_agent_loop import run_tool


def test_known_order_returns_json_and_no_error():
    # call run_tool("get_order_status", {"order_id": "T-1002"})
    # check is_error is False and json.loads(text)["status"] == "shipped"
    ...


def test_unknown_order_is_data_not_an_exception():
    # "T-9999" is not in ORDERS: what do you expect in the text? is it an "error" for the model?
    ...


def test_unknown_tool_name_is_an_error():
    ...


def test_wrong_argument_type_is_an_error():
    # {"order_id": 5}: does Pydantic accept a number for a str field? Find out by running it.
    ...


def test_missing_argument_is_an_error():
    ...
