import pytest

from dvagg.csvutil import safe_cell


@pytest.mark.parametrize("value", ["-5", "+5", "-0.25", "-1,5", "-.5", "-1e-3", "42", "text"])
def test_numbers_and_plain_text_are_unchanged(value):
    assert safe_cell(value) == value


@pytest.mark.parametrize(
    "value",
    ["=SUM(1)", "+1+2", "-5+cmd", "-1-1", "@SUM(A1)", "-", "+", "-abc", "\t=1"],
)
def test_formulas_are_neutralised(value):
    assert safe_cell(value) == "'" + value
