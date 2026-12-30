"""Translate supported legacy expressions without evaluating legacy source."""

import ast
import json
import re

_WORDS = {
    "GREATER THAN OR EQUAL TO": ">=", "LESS THAN OR EQUAL TO": "<=",
    "GREATER THAN": ">", "LESS THAN": "<", "NOT EQUAL TO": "!=",
    "EQUAL TO": "==", "AND": "and", "OR": "or", "NOT": "not",
    "TRUE": "True", "FALSE": "False", "ZERO": "0", "ZEROS": "0",
}
_TOKEN = re.compile(
    r"""'(?:''|[^'])*'|"(?:""|[^"])*"|"""
    + "|".join(r"\b" + word.replace(" ", r"\s+") + r"\b" for word in _WORDS)
    + r"|[a-z_][a-z_0-9]*(?:-[a-z_0-9]+)*|\d+(?:\.\d+)?|<>|!=|>=|<=|==|[()+*/=<>-]|\s+",
    re.I,
)
_OPERATORS = {
    ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/",
    ast.Gt: ">", ast.GtE: ">=", ast.Lt: "<", ast.LtE: "<=", ast.Eq: "==", ast.NotEq: "!=",
}


def field(name: str) -> str:
    if not re.fullmatch(r"[a-zA-Z_][\w-]*", name):
        raise ValueError(f"Unsupported field {name!r}")
    return re.sub(r"^(ws_|p_|v_)", "", name.lower().replace("-", "_"))


def expression(raw: str, python: bool, cobol: bool) -> str:
    tokens = []
    names = {}
    offset = 0
    pattern = _TOKEN if cobol else _SQL_TOKEN
    for match in pattern.finditer(raw):
        if match.start() != offset:
            raise ValueError(f"Unsupported expression {raw!r}")
        offset = match.end()
        token = match[0]
        key = " ".join(token.upper().split())
        if not key:
            continue
        if key in _WORDS:
            tokens.append(_WORDS[key])
        elif token[0] in "'\"":
            tokens.append(repr(token[1:-1].replace(token[0] * 2, token[0])))
        elif token[0].isalpha() or token[0] == "_":
            alias = f"var{len(names)}"
            names[alias] = field(token)
            tokens.append(alias)
        else:
            tokens.append({"=": "==", "<>": "!="}.get(token, token))
    if offset != len(raw):
        raise ValueError(f"Unsupported expression {raw!r}")

    def render(node):
        if isinstance(node, ast.Constant):
            return repr(node.value) if python else json.dumps(node.value)
        if isinstance(node, ast.Name):
            return f's[{json.dumps(names[node.id])}]'
        if isinstance(node, ast.UnaryOp):
            op = {ast.USub: "-", ast.UAdd: "+", ast.Not: "not " if python else "!"}.get(type(node.op))
            if op:
                return f"({op}{render(node.operand)})"
        if isinstance(node, ast.BoolOp):
            op = (" and " if python else " && ") if isinstance(node.op, ast.And) else (" or " if python else " || ")
            return "(" + op.join(map(render, node.values)) + ")"
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            return f"({render(node.left)} {_OPERATORS[type(node.op)]} {render(node.right)})"
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _OPERATORS:
            op = _OPERATORS[type(node.ops[0])]
            if not python and op in ("==", "!="):
                op += "="
            return f"({render(node.left)} {op} {render(node.comparators[0])})"
        raise ValueError(f"Unsupported expression {raw!r}")

    try:
        return render(ast.parse(" ".join(tokens), mode="eval").body)
    except SyntaxError as exc:
        raise ValueError(f"Invalid expression {raw!r}") from exc


_SQL_TOKEN = re.compile(_TOKEN.pattern.replace("(?:-[a-z_0-9]+)*", ""), re.I)
