"""
Safely evaluate arithmetic formulas that combine values already measured
by picometer, e.g. a lateral offset `sqrt(distO**2 - distV**2)`.

Formulas are parsed with Python's own `ast` module, but never executed
with `eval`: instead, `Formula` walks the parsed tree itself and accepts
only numbers, names of evaluation table columns, the arithmetic operators
`+ - * / **`, and the functions listed in `FUNCTIONS`. Anything else, e.g.
`__import__('os')`, attribute access, or strings, raises `FormulaError`,
so a routine file can not run arbitrary code.

All functions come from `uncertainties.umath`, so a formula works for both
plain floats and `UFloat`s. Since the values are taken straight from the
evaluation table, a `UFloat` keeps its correlation with every atom it was
computed from, and the su of the result is propagated correctly.
"""

import ast
import math
import operator
import re
from typing import Any, Callable, Mapping, Union

import uncertainties as uc
from uncertainties import umath

from picometer.utility import uabs


Number = Union[float, uc.UFloat]

BINARY_OPERATORS: dict[type[ast.operator], Callable[[Number, Number], Number]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}

UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[Number], Number]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

FUNCTIONS: dict[str, Callable[..., Number]] = {
    'abs': uabs,
    'acos': umath.acos,
    'asin': umath.asin,
    'atan': umath.atan,
    'atan2': umath.atan2,
    'cos': umath.cos,
    'degrees': umath.degrees,
    'exp': umath.exp,
    'hypot': umath.hypot,
    'log': umath.log,
    'log10': umath.log10,
    'radians': umath.radians,
    'sin': umath.sin,
    'sqrt': umath.sqrt,
    'tan': umath.tan,
}

CONSTANTS: dict[str, float] = {
    'pi': math.pi,
}

QUOTED_NAME = re.compile(r'`([^`]+)`')


class FormulaError(ValueError):
    """Raised when a formula is not valid or refers to an unknown name."""


class Formula:
    """
    An arithmetic formula, parsed once and then evaluated for many rows.

    Names in the formula refer to columns of the evaluation table.
    Column names that are not valid Python names, e.g. `C(11)_x`
    or `001_plane_angle`, must be quoted with backticks, as in pandas:
    ``Formula('`C(11)_x` - `C(12)_x`')``.

    >>> Formula('sqrt(a**2 + b**2)').evaluate({'a': 3.0, 'b': 4.0})
    5.0
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.column_names: dict[str, str] = {}  # Python name -> column name
        python_text = QUOTED_NAME.sub(self._replace_quoted_name, text)
        try:
            self.tree: ast.Expression = ast.parse(python_text.strip(), mode='eval')
        except SyntaxError as e:
            raise FormulaError(f'Formula {text!r} is not valid: {e.msg}') from e
        self._validate(self.tree.body)

    def __repr__(self) -> str:
        return f'{self.__class__.__name__}({self.text!r})'

    def _replace_quoted_name(self, match: re.Match) -> str:
        """Replace a backtick-quoted column name with a valid Python name."""
        python_name = f'_column_{len(self.column_names)}'
        self.column_names[python_name] = match.group(1)
        return python_name

    def _validate(self, node: ast.expr) -> None:
        """Raise `FormulaError` if the tree contains anything not allowed."""
        if isinstance(node, ast.Constant):
            is_number = isinstance(node.value, (int, float))
            if not is_number or isinstance(node.value, bool):  # bool is an int
                raise FormulaError(f'Only numbers are allowed, not {node.value!r}')
        elif isinstance(node, ast.Name):
            pass  # checked during evaluation, when column names are known
        elif isinstance(node, ast.BinOp) and type(node.op) in BINARY_OPERATORS:
            self._validate(node.left)
            self._validate(node.right)
        elif isinstance(node, ast.UnaryOp) and type(node.op) in UNARY_OPERATORS:
            self._validate(node.operand)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
                allowed = ', '.join(FUNCTIONS)
                raise FormulaError(f'Unknown function in {self.text!r}; '
                                   f'allowed functions: {allowed}')
            if node.keywords:
                raise FormulaError(f'Keyword arguments are not allowed: {self.text!r}')
            for argument in node.args:
                self._validate(argument)
        else:
            raise FormulaError(f'{type(node).__name__} is not allowed '
                               f'in formula {self.text!r}')

    def evaluate(self, values: Mapping[str, Any]) -> Number:
        """Evaluate the formula, reading named values from `values`,
        e.g. one row of the evaluation table converted to a dict."""
        return self._evaluate(self.tree.body, values)

    def _evaluate(self, node: ast.expr, values: Mapping[str, Any]) -> Number:
        """Recursively evaluate one (already validated) node of the tree."""
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self._look_up(node.id, values)
        if isinstance(node, ast.BinOp):
            left = self._evaluate(node.left, values)
            right = self._evaluate(node.right, values)
            return BINARY_OPERATORS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp):
            operand = self._evaluate(node.operand, values)
            return UNARY_OPERATORS[type(node.op)](operand)
        # the only remaining option, guaranteed by `_validate`, is ast.Call
        arguments = [self._evaluate(a, values) for a in node.args]
        return FUNCTIONS[node.func.id](*arguments)

    def _look_up(self, python_name: str, values: Mapping[str, Any]) -> Number:
        """Return the value of a column (or constant) called `python_name`."""
        name = self.column_names.get(python_name, python_name)
        if name in values:
            value = values[name]
            if isinstance(value, str):
                raise FormulaError(f'Column {name!r} holds text {value!r}: '
                                   f'use values evaluated in this run, not `read`')
            return value
        if name in CONSTANTS:
            return CONSTANTS[name]
        raise FormulaError(f'Unknown name {name!r} in formula {self.text!r}')

