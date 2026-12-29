"""A malformed tool call comes back to the model as an error it can fix."""

import pytest
from pydantic import ValidationError

import app.tools  # noqa: F401 - registers the tools
from app.tools.registry import get_tool_spec, invalid_arguments_result


def test_a_bad_argument_is_named():
    spec = get_tool_spec("request_refund")
    for amount in ({}, {"amount": "a lot"}):
        with pytest.raises(ValidationError) as error:
            spec.args_schema.model_validate({"txn_ref": "TXN-1", "reason": "duplicate"} | amount)
        result = invalid_arguments_result(spec, error.value)
        assert result["error"] == "invalid_arguments"
        assert [f["field"] for f in result["fields"]] == ["amount"]
        assert result["fields"][0]["problem"]
        assert "amount" in result["expected_schema"]["properties"]
        assert "request_refund" in result["hint"]
