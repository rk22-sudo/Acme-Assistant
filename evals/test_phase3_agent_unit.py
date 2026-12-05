from types import SimpleNamespace

import pytest

from app.agent import _leaf, build_args, to_declaration


def _tool(props, required):
    return SimpleNamespace(name="t", description="d", input_schema={"properties": props, "required": required})


def test_user_id_is_hidden_from_the_model():
    d = to_declaration(_tool({"user_id": {"type": "integer"}, "leave_type": {"type": "string"}},
                             ["user_id", "leave_type"]))
    assert "user_id" not in d.parameters.properties
    assert d.parameters.required == ["leave_type"]


def test_tool_with_only_identity_has_no_parameters():
    assert to_declaration(_tool({"user_id": {"type": "integer"}}, ["user_id"])).parameters is None


def test_unsupported_argument_type_fails_loudly():
    with pytest.raises(ValueError):
        to_declaration(_tool({"x": {"type": "array"}}, ["x"]))


def test_model_supplied_identity_is_overwritten():
    args = build_args("get_leave_balance", {"user_id": 2}, {"get_leave_balance"}, 1)
    assert args == {"user_id": 1}


def test_identity_not_added_to_tools_that_do_not_take_it():
    assert build_args("search_x", {"channel": "general", "text": "hi"}, set(), 1) == {
        "channel": "general", "text": "hi"}


def test_leaf_unwraps_nested_exception_groups():
    inner = ValueError("boom")
    group = BaseExceptionGroup("outer", [ExceptionGroup("inner", [inner])])
    assert _leaf(group) is inner