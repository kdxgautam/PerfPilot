"""Differential diagnostic for the M19 Stage 1 accepted candidate (not part of the protected suite).

Prints one JSON line per case: the srepr/type/shape of the result, or the exception type and
message. Run once per implementation and compare byte for byte.
"""

import json

from sympy import (
    EX, EXRAW, QQ, ZZ, Derivative, Dummy, Function, ImmutableMatrix, ImmutableSparseMatrix,
    Integral, Lambda, Matrix, MatrixSymbol, MutableSparseMatrix, Rational, Subs, Symbol, Wild,
    cos, eye, ones, sin, srepr, symbols, zeros,
)
from sympy.core.cache import clear_cache
from sympy.core.symbol import uniquely_named_symbol
from sympy.polys.matrices import DomainMatrix

x, y, tau, tau0, _tau = symbols("x y tau tau0 _tau")
f, g = Function("f"), Function("tau")
d = Dummy("tau")
w = Wild("tau")


def strip(s):
    return str(s).rstrip("1234567890")


def uns(*args, **kwargs):
    return uniquely_named_symbol(*args, **kwargs)


def unsym_cases():
    yield "no_exprs", lambda: uns("x")
    yield "single_symbol", lambda: uns("x", x)
    yield "numbered_collisions", lambda: uns("x", (x, Symbol("x0")))
    yield "symbol_and_function_same_name", lambda: uns("tau", [g(x) + tau])
    yield "undef_only", lambda: uns("tau", [g(y)], compare=strip, modify=lambda s: "_" + s)
    yield "nested_undef", lambda: uns("f", [f(g(x)), g(f(y))])
    yield "dummy_and_wild", lambda: uns("tau", [d + 1, w * x])
    yield "bound_variables", lambda: uns("x", [Integral(x, (x, 0, 1)), Derivative(f(x), x)])
    yield "lambda_and_subs", lambda: uns("y", [Lambda(y, y + 1), Subs(f(y), y, 2)])
    yield "trig_and_rationals", lambda: uns("x", [sin(x) + cos(Rational(1, 3))])
    yield "matrix_entries", lambda: uns("tau", Matrix([[tau0, g(x)], [_tau, 1]]),
                                         compare=strip, modify=lambda s: "_" + s)
    yield "immutable_sparse_matrix", lambda: uns("tau", ImmutableSparseMatrix([[0, tau], [x, 0]]),
                                                 compare=strip)
    yield "matrix_symbol", lambda: uns("A", [MatrixSymbol("A", 2, 2)[0, 0]])
    yield "assumptions_kept", lambda: (lambda s: (s, s.is_positive))(uns("x", x, positive=True))
    yield "default_pair", lambda: uns(("x", 1), x)
    yield "non_basic_raises", lambda: uns("x", [x, 3])
    yield "string_exprs_raise", lambda: uns("x", ["x"])


def matrices():
    yield "dense_int", Matrix([[1, 2, 3], [4, 5, 6]])
    yield "dense_symbolic", Matrix([[x, sin(y)], [f(x), Rational(1, 2)]])
    yield "immutable", ImmutableMatrix([[1, x], [y, 2]])
    yield "sparse", MutableSparseMatrix([[0, 3], [x, 0]])
    yield "immutable_sparse", ImmutableSparseMatrix([[0, 0], [0, y]])
    yield "eye", eye(4)
    yield "zeros", zeros(2, 3)
    yield "empty", Matrix(0, 3, [])
    yield "column", ones(5, 1)
    yield "domain_ZZ", Matrix(DomainMatrix([[ZZ(1), ZZ(2)], [ZZ(3), ZZ(4)]], (2, 2), ZZ).to_Matrix())
    yield "domain_QQ", DomainMatrix([[QQ(1, 2), QQ(3)], [QQ(0), QQ(5, 7)]], (2, 2), QQ).to_Matrix()
    yield "domain_EX", DomainMatrix([[EX(x), EX(1)]], (1, 2), EX).to_Matrix()
    yield "domain_EXRAW", DomainMatrix([[EXRAW(x), EXRAW(y)]], (1, 2), EXRAW).to_Matrix()


KEYS = [0, 1, 3, -1, -2, 5, 6, 100, -100, slice(None), slice(1, 4), slice(None, None, -1),
        slice(10, 20), (0, 1), (-1, 0), (0, slice(None)), 1.0, "1", None, True]


def describe(value):
    if isinstance(value, tuple):
        return [describe(v) for v in value]
    if isinstance(value, list):
        return {"list": [describe(v) for v in value]}
    if isinstance(value, bool) or value is None:
        return {"value": value}
    return {"type": type(value).__name__, "srepr": srepr(value),
            "shape": getattr(value, "shape", None)}


def run(name, case):
    clear_cache()
    try:
        out = {"result": describe(case())}
    except Exception as error:
        out = {"error": type(error).__name__, "message": str(error)}
    print(json.dumps({"case": name, **out}, sort_keys=True))


for name, case in unsym_cases():
    run("uns:" + name, case)
for mname, matrix in matrices():
    for key in KEYS:
        run(f"getitem:{mname}:{key!r}", lambda m=matrix, k=key: m[k])
    run(f"iterate:{mname}", lambda m=matrix: list(m))
    run(f"tolist_flat:{mname}", lambda m=matrix: [m[i] for i in range(len(m))])
# The workload's own call path, at a small size.
run("solve_small", lambda: eye(30).solve(ones(30, 1)))
run("gauss_params", lambda: Matrix([[1, 2], [2, 4]]).gauss_jordan_solve(Matrix([3, 6])))
run("gauss_collision", lambda: Matrix([[1, 1], [2, 2]]).gauss_jordan_solve(Matrix([tau0, 2 * tau0])))
run("gauss_undef_collision", lambda: Matrix([[1, 1], [0, 0]]).gauss_jordan_solve(Matrix([g(x), 0])))
