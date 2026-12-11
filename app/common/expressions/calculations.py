import ast
import operator
from collections.abc import Callable, Mapping
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Any

from app.common.exceptions import WTFormRenderableException

_OPERATIONS: dict[type[ast.operator], Callable[[Decimal, Decimal], Decimal]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


class InvalidCalculation(WTFormRenderableException):
    def __init__(self) -> None:
        message = "Enter a formula using numbers, references, brackets and the symbols +, -, * and /"
        super().__init__(message, message, field_name="calculation")


@lru_cache(maxsize=256)
def _parse(formula: str) -> ast.expr:
    if len(formula) > 2000:
        raise InvalidCalculation()
    try:
        node = ast.parse(formula.strip(), mode="eval").body
    except SyntaxError as exc:
        raise InvalidCalculation() from exc

    for index, part in enumerate(ast.walk(node)):
        if index >= 512:
            raise InvalidCalculation()
        match part:
            case ast.BinOp(op=op) if type(op) in _OPERATIONS:
                pass
            case ast.UnaryOp(op=ast.UAdd() | ast.USub()):
                pass
            case ast.Constant(value=value) if type(value) in (int, float):
                literal = _literal(formula, part)
                if not literal.is_finite() or abs(literal.adjusted()) > 100:
                    raise InvalidCalculation()
            case ast.Attribute(value=ast.Name()) | ast.Name() | ast.Load() | ast.operator() | ast.unaryop():
                pass
            case _:
                raise InvalidCalculation()
    return node


def _literal(formula: str, node: ast.Constant) -> Decimal:
    if type(node.value) is int:
        return Decimal(node.value)
    source = ast.get_source_segment(formula.strip(), node)
    assert source is not None
    return Decimal(source)


def validate_calculation(formula: str) -> None:
    try:
        _parse(formula)
    except ArithmeticError as exc:
        raise InvalidCalculation() from exc


def _number(value: object) -> Decimal:
    if type(value) is int or isinstance(value, Decimal):
        number = Decimal(value)
        if number.is_finite():
            return number
    raise ValueError("A calculation input is not a finite number")


def _evaluate(node: ast.expr, formula: str, context: Mapping[str, Any]) -> Decimal:
    match node:
        case ast.Constant():
            return _literal(formula, node)
        case ast.Name(id=name):
            return _number(context[name])
        case ast.Attribute(value=ast.Name(id=name), attr=column):
            return _number(context[name][column])
        case ast.UnaryOp(op=ast.USub(), operand=operand):
            return -_evaluate(operand, formula, context)
        case ast.UnaryOp(op=ast.UAdd(), operand=operand):
            return _evaluate(operand, formula, context)
        case ast.BinOp(left=left, op=op, right=right):
            return _OPERATIONS[type(op)](_evaluate(left, formula, context), _evaluate(right, formula, context))
        case _:
            raise InvalidCalculation()


def calculate_answer(formula: str, context: Mapping[str, Any], decimal_places: int | None) -> Decimal | int | None:
    try:
        result = _evaluate(_parse(formula), formula, context)
        if decimal_places is None:
            return int(result.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return result.quantize(Decimal(1).scaleb(-decimal_places), rounding=ROUND_HALF_UP)
    except ArithmeticError, KeyError, TypeError, ValueError, InvalidCalculation:
        return None
