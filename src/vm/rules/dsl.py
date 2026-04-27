"""Condition DSL — a CEL subset.

Grammar (informal):
    expr   := or
    or     := and ('||' and)*
    and    := comp ('&&' comp)*
    comp   := add ((<|<=|>|>=|==|!=) add | 'in' add)?
    add    := mul (('+'|'-') mul)*
    mul    := unary (('*'|'/') unary)*
    unary  := '!' unary | '-' unary | atom
    atom   := number | string | bool | null | path | func '(' arglist ')'
            | '(' expr ')' | '[' arglist? ']'
    path   := IDENT ('.' IDENT)*
    func   := 'now' | 'duration' | 'len'

Allowed roots in `path`: person, facility, feature, drawdown, deposit,
limit_change, jurisdiction. Anything else fails compile.

No `eval()`, no `exec()` — explicit AST walker only.
"""

from __future__ import annotations

import re
import datetime as _dt
from dataclasses import dataclass
from typing import Any, Callable

# ── Errors ────────────────────────────────────────────────────────────────

class DSLError(Exception):
    pass


# ── AST ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class AST:
    """Marker base."""

@dataclass(frozen=True)
class Lit(AST):
    value: Any

@dataclass(frozen=True)
class Path(AST):
    parts: tuple[str, ...]

@dataclass(frozen=True)
class Call(AST):
    name: str
    args: tuple[AST, ...]

@dataclass(frozen=True)
class List_(AST):
    items: tuple[AST, ...]

@dataclass(frozen=True)
class Unary(AST):
    op: str
    rhs: AST

@dataclass(frozen=True)
class Binary(AST):
    op: str
    lhs: AST
    rhs: AST


_ALLOWED_ROOTS = {
    "person", "facility", "feature", "drawdown", "deposit",
    "limit_change", "jurisdiction",
}
_ALLOWED_FUNCS: dict[str, Callable[..., Any]] = {
    "now":      lambda: _dt.datetime.now(_dt.timezone.utc),
    "duration": None,   # special — see _eval_call
    "len":      lambda x: len(x),
}


# ── Tokenizer ─────────────────────────────────────────────────────────────

_TOKEN_RE = re.compile(
    r"""
    \s+                     |
    (?P<NUM>     \d+(?:\.\d+)? )                 |
    (?P<STR>     '(?:[^'\\]|\\.)*'   )           |
    (?P<IDENT>   [A-Za-z_][A-Za-z_0-9]* )        |
    (?P<OP>      ==|!=|<=|>=|&&|\|\||[<>+\-*/!()\[\],.] )
    """,
    re.VERBOSE | re.DOTALL,
)

def _tokenize(src: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(src):
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise DSLError(f"unexpected char at {pos!r}: {src[pos]!r}")
        if m.group("NUM"):
            out.append(("NUM", m.group("NUM")))
        elif m.group("STR"):
            out.append(("STR", m.group("STR")[1:-1]))
        elif m.group("IDENT"):
            tok = m.group("IDENT")
            if tok in ("true", "false", "null", "in"):
                out.append((tok.upper(), tok))
            else:
                out.append(("IDENT", tok))
        elif m.group("OP"):
            out.append(("OP", m.group("OP")))
        # else whitespace — drop
        pos = m.end()
    out.append(("EOF", ""))
    return out


# ── Parser (recursive descent) ────────────────────────────────────────────

class _Parser:
    def __init__(self, src: str):
        self.toks = _tokenize(src)
        self.i = 0

    def _peek(self, n: int = 0) -> tuple[str, str]:
        return self.toks[self.i + n]

    def _eat(self, kind: str, val: str | None = None) -> tuple[str, str]:
        k, v = self._peek()
        if k != kind or (val is not None and v != val):
            raise DSLError(f"expected {kind}{'/'+val if val else ''}, got {k}/{v}")
        self.i += 1
        return k, v

    def parse(self) -> AST:
        node = self._or()
        if self._peek()[0] != "EOF":
            raise DSLError(f"trailing tokens: {self.toks[self.i:]!r}")
        return node

    def _or(self) -> AST:
        lhs = self._and()
        while self._peek() == ("OP", "||"):
            self.i += 1
            lhs = Binary("||", lhs, self._and())
        return lhs

    def _and(self) -> AST:
        lhs = self._comp()
        while self._peek() == ("OP", "&&"):
            self.i += 1
            lhs = Binary("&&", lhs, self._comp())
        return lhs

    def _comp(self) -> AST:
        lhs = self._add()
        k, v = self._peek()
        if k == "OP" and v in ("==", "!=", "<", "<=", ">", ">="):
            self.i += 1
            return Binary(v, lhs, self._add())
        if k == "IN":
            self.i += 1
            return Binary("in", lhs, self._add())
        return lhs

    def _add(self) -> AST:
        lhs = self._mul()
        while self._peek()[0] == "OP" and self._peek()[1] in ("+", "-"):
            op = self._peek()[1]; self.i += 1
            lhs = Binary(op, lhs, self._mul())
        return lhs

    def _mul(self) -> AST:
        lhs = self._unary()
        while self._peek()[0] == "OP" and self._peek()[1] in ("*", "/"):
            op = self._peek()[1]; self.i += 1
            lhs = Binary(op, lhs, self._unary())
        return lhs

    def _unary(self) -> AST:
        k, v = self._peek()
        if k == "OP" and v in ("!", "-"):
            self.i += 1
            return Unary(v, self._unary())
        return self._atom()

    def _atom(self) -> AST:
        k, v = self._peek()
        if k == "NUM":
            self.i += 1
            return Lit(float(v) if "." in v else int(v))
        if k == "STR":
            self.i += 1
            return Lit(v)
        if k == "TRUE":
            self.i += 1; return Lit(True)
        if k == "FALSE":
            self.i += 1; return Lit(False)
        if k == "NULL":
            self.i += 1; return Lit(None)
        if k == "OP" and v == "(":
            self.i += 1
            inner = self._or()
            self._eat("OP", ")")
            return inner
        if k == "OP" and v == "[":
            self.i += 1
            items: list[AST] = []
            if self._peek() != ("OP", "]"):
                items.append(self._or())
                while self._peek() == ("OP", ","):
                    self.i += 1
                    items.append(self._or())
            self._eat("OP", "]")
            return List_(tuple(items))
        if k == "IDENT":
            # path or call
            parts = [v]; self.i += 1
            while self._peek() == ("OP", "."):
                self.i += 1
                _, p = self._eat("IDENT")
                parts.append(p)
            if self._peek() == ("OP", "("):
                self.i += 1
                args: list[AST] = []
                if self._peek() != ("OP", ")"):
                    args.append(self._or())
                    while self._peek() == ("OP", ","):
                        self.i += 1
                        args.append(self._or())
                self._eat("OP", ")")
                if len(parts) != 1:
                    raise DSLError(f"qualified function calls not supported: {parts!r}")
                if parts[0] not in _ALLOWED_FUNCS:
                    raise DSLError(
                        f"function {parts[0]!r} not allowed; "
                        f"must be one of {sorted(_ALLOWED_FUNCS)}"
                    )
                return Call(parts[0], tuple(args))
            if parts[0] not in _ALLOWED_ROOTS:
                raise DSLError(
                    f"path root {parts[0]!r} not allowed; "
                    f"must be one of {sorted(_ALLOWED_ROOTS)}"
                )
            return Path(tuple(parts))
        raise DSLError(f"unexpected token {k}/{v}")


def compile_expr(src: str) -> AST:
    return _Parser(src).parse()


# ── Evaluator ─────────────────────────────────────────────────────────────

def _resolve(path: tuple[str, ...], ctx: dict[str, Any]) -> Any:
    cur: Any = ctx.get(path[0])
    for p in path[1:]:
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(p)
        else:
            cur = getattr(cur, p, None)
    return cur


def _parse_duration(s: str) -> _dt.timedelta:
    m = re.fullmatch(r"(\d+)([dhms])", s)
    if not m:
        raise DSLError(f"invalid duration {s!r} (use Nd / Nh / Nm / Ns)")
    n, unit = int(m.group(1)), m.group(2)
    return {
        "d": _dt.timedelta(days=n),
        "h": _dt.timedelta(hours=n),
        "m": _dt.timedelta(minutes=n),
        "s": _dt.timedelta(seconds=n),
    }[unit]


def eval_expr(node: AST, ctx: dict[str, Any]) -> Any:
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Path):
        return _resolve(node.parts, ctx)
    if isinstance(node, List_):
        return [eval_expr(it, ctx) for it in node.items]
    if isinstance(node, Call):
        return _eval_call(node, ctx)
    if isinstance(node, Unary):
        v = eval_expr(node.rhs, ctx)
        if node.op == "!":
            return not v
        if node.op == "-":
            return -v
        raise DSLError(f"unknown unary op {node.op}")
    if isinstance(node, Binary):
        return _eval_binary(node, ctx)
    raise DSLError(f"unknown node {type(node).__name__}")


def _eval_call(node: Call, ctx: dict[str, Any]) -> Any:
    if node.name == "duration":
        if len(node.args) != 1:
            raise DSLError("duration() takes one string arg")
        s = eval_expr(node.args[0], ctx)
        if not isinstance(s, str):
            raise DSLError("duration() arg must be a string")
        return _parse_duration(s)
    if node.name not in _ALLOWED_FUNCS:
        raise DSLError(f"unknown function {node.name!r}")
    fn = _ALLOWED_FUNCS[node.name]
    return fn(*(eval_expr(a, ctx) for a in node.args))


def _eval_binary(node: Binary, ctx: dict[str, Any]) -> Any:
    # Short-circuit
    if node.op == "&&":
        return bool(eval_expr(node.lhs, ctx)) and bool(eval_expr(node.rhs, ctx))
    if node.op == "||":
        return bool(eval_expr(node.lhs, ctx)) or bool(eval_expr(node.rhs, ctx))

    a = eval_expr(node.lhs, ctx)
    b = eval_expr(node.rhs, ctx)

    if node.op == "+":  return a + b
    if node.op == "-":  return a - b
    if node.op == "*":  return a * b
    if node.op == "/":  return a / b
    if node.op == "==": return a == b
    if node.op == "!=": return a != b
    if node.op == "<":
        if a is None or b is None: return False
        return a < b
    if node.op == "<=":
        if a is None or b is None: return False
        return a <= b
    if node.op == ">":
        if a is None or b is None: return False
        return a > b
    if node.op == ">=":
        if a is None or b is None: return False
        return a >= b
    if node.op == "in":
        if b is None: return False
        return a in b
    raise DSLError(f"unknown binary op {node.op!r}")
