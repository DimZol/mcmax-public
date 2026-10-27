# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Evaluator for OptiFine CEM animation expressions.

A `.jem` part may carry `animations`: assignments such as `"neck.rx": "-head.rx * 0.5 +
torad(-22.5)"` that the game re-evaluates every frame from the entity state. Most of them
are really a rest pose written as an expression, so evaluating them once with the entity
state at rest (every parameter 0 / false) gives the pose the pack author intended.

Grammar (OptiFine's): numbers, names (`pi`, `true`, `false`, entity parameters such as
`limb_swing`, dotted references such as `head.rx` or `var.counter`), unary `- + !`, binary
`* / %`, `+ -`, `< > <= >=`, `== !=`, `&&`, `||`, parentheses and function calls. Booleans are
1.0 / 0.0. Names are resolved through a caller-supplied lookup. Pure Python, no bpy.
"""

from __future__ import annotations

import math
import re
from typing import Callable

Lookup = Callable[[str], float]


class ExprError(ValueError):
    """An expression that cannot be parsed or uses an unknown function."""


_TOKEN = re.compile(
    r"\s*(?:(?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
    r"|(?P<op>&&|\|\||==|!=|<=|>=|[-+*/%<>!(),]))")


def _tokens(text: str) -> list:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None or m.end() == pos:
            raise ExprError(f"unexpected character at {pos}: {text[pos:pos + 10]!r}")
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


def _b(x: bool) -> float:
    return 1.0 if x else 0.0


def _if(*args: float) -> float:
    """if(c1, v1, c2, v2, ..., else)."""
    if len(args) < 3 or len(args) % 2 == 0:
        raise ExprError("if() needs condition/value pairs and an else value")
    for i in range(0, len(args) - 1, 2):
        if args[i]:
            return args[i + 1]
    return args[-1]


def _frac(x: float) -> float:
    return x - math.floor(x)


def _safe(fn):
    def call(*args):
        try:
            return float(fn(*args))
        except (ValueError, ZeroDivisionError, OverflowError):
            return 0.0
    return call


_FUNCTIONS = {
    "sin": _safe(math.sin), "cos": _safe(math.cos), "tan": _safe(math.tan),
    "asin": _safe(math.asin), "acos": _safe(math.acos), "atan": _safe(math.atan),
    "atan2": _safe(math.atan2), "torad": _safe(math.radians), "todeg": _safe(math.degrees),
    "min": _safe(min), "max": _safe(max), "abs": _safe(abs),
    "clamp": _safe(lambda x, lo, hi: min(max(x, lo), hi)),
    "floor": _safe(math.floor), "ceil": _safe(math.ceil), "round": _safe(round),
    "exp": _safe(math.exp), "log": _safe(math.log), "pow": _safe(math.pow),
    "sqrt": _safe(math.sqrt), "frac": _safe(_frac), "signum": _safe(lambda x: (x > 0) - (x < 0)),
    "fmod": _safe(math.fmod), "lerp": _safe(lambda k, a, b: a + (b - a) * k),
    "if": _if, "ifb": _if,
    "between": _safe(lambda x, lo, hi: _b(lo <= x <= hi)),
    "equals": _safe(lambda x, y, eps: _b(abs(x - y) <= eps)),
    "in": _safe(lambda x, *vals: _b(x in vals)),
    "print": _safe(lambda _id, _n, x: x), "printb": _safe(lambda _id, _n, x: x),
    "random": _safe(lambda *_a: 0.5),
}
_CONSTANTS = {"pi": math.pi, "true": 1.0, "false": 0.0}


class _Parser:
    """Recursive descent into nested closures (lookup -> float)."""

    def __init__(self, text: str):
        self.toks = _tokens(text)
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, value=None):
        kind, tok = self.peek()
        if kind is None or (value is not None and tok != value):
            raise ExprError(f"expected {value or 'a token'}, got {tok!r}")
        self.i += 1
        return kind, tok

    def parse(self):
        node = self.binary(0)
        if self.i != len(self.toks):
            raise ExprError(f"unexpected {self.peek()[1]!r}")
        return node

    _LEVELS = (("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"),
               ("*", "/", "%"))

    def binary(self, level: int):
        if level == len(self._LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek()[0] == "op" and self.peek()[1] in self._LEVELS[level]:
            op = self.take()[1]
            right = self.binary(level + 1)
            left = self._combine(op, left, right)
        return left

    @staticmethod
    def _combine(op, a, b):
        if op == "+":
            return lambda env: a(env) + b(env)
        if op == "-":
            return lambda env: a(env) - b(env)
        if op == "*":
            return lambda env: a(env) * b(env)
        if op == "/":
            return lambda env: (a(env) / d) if (d := b(env)) else 0.0
        if op == "%":
            return lambda env: math.fmod(a(env), d) if (d := b(env)) else 0.0
        if op == "<":
            return lambda env: _b(a(env) < b(env))
        if op == ">":
            return lambda env: _b(a(env) > b(env))
        if op == "<=":
            return lambda env: _b(a(env) <= b(env))
        if op == ">=":
            return lambda env: _b(a(env) >= b(env))
        if op == "==":
            return lambda env: _b(a(env) == b(env))
        if op == "!=":
            return lambda env: _b(a(env) != b(env))
        if op == "&&":
            return lambda env: _b(bool(a(env)) and bool(b(env)))
        return lambda env: _b(bool(a(env)) or bool(b(env)))

    def unary(self):
        kind, tok = self.peek()
        if kind == "op" and tok in ("-", "+", "!"):
            self.take()
            inner = self.unary()
            if tok == "-":
                return lambda env: -inner(env)
            if tok == "!":
                return lambda env: _b(not inner(env))
            return inner
        return self.primary()

    def primary(self):
        kind, tok = self.take()
        if kind == "num":
            value = float(tok)
            return lambda env: value
        if kind == "op" and tok == "(":
            node = self.binary(0)
            self.take(")")
            return node
        if kind == "name":
            if self.peek() == ("op", "("):
                self.take("(")
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self.binary(0))
                    while self.peek() == ("op", ","):
                        self.take(",")
                        args.append(self.binary(0))
                self.take(")")
                fn = _FUNCTIONS.get(tok)
                if fn is None:
                    raise ExprError(f"unknown function {tok}()")
                return lambda env: fn(*(arg(env) for arg in args))
            if tok in _CONSTANTS:
                value = _CONSTANTS[tok]
                return lambda env: value
            return lambda env: float(env(tok))
        raise ExprError(f"unexpected {tok!r}")


_CACHE: dict = {}


def compile_expr(text: str):
    """Parse once; returns a function lookup -> float. Raises ExprError."""
    node = _CACHE.get(text)
    if node is None:
        node = _CACHE[text] = _Parser(str(text)).parse()
    return node


def evaluate(text, lookup: Lookup) -> float:
    """Value of an expression (a number is accepted as is). Raises ExprError."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    return compile_expr(str(text))(lookup)
