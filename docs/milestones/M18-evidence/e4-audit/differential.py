"""Differential diagnostic for E4 candidate 1 (not part of the protected suite).

Run once per implementation; prints one JSON line per case with the type, srepr of every
returned object, raised exception type and message, and the free-variable index.
"""

import json
import sys

from sympy import (
    Eq, Function, ImmutableMatrix, Matrix, MutableSparseMatrix, Rational, S, Symbol, eye,
    ones, srepr, symbols, zeros,
)
from sympy.core.cache import clear_cache

x, y, a, b, c, d = symbols("x y a b c d")
tau0, tau, _tau = Symbol("tau0"), Symbol("tau"), Symbol("_tau")
f = Function("tau")


def cases():
    # Zero parameters (rank == columns): the path the candidate changes.
    yield "eye5_ones", lambda: eye(5).gauss_jordan_solve(ones(5, 1))
    yield "eye5_ones_freevar", lambda: eye(5).gauss_jordan_solve(ones(5, 1), freevar=True)
    yield "eye40_solve", lambda: eye(40).solve(ones(40, 1))
    yield "dense_full_rank", lambda: Matrix([[2, 1, 0], [1, 3, 1], [0, 1, 4]]).gauss_jordan_solve(
        Matrix([1, 2, 3]))
    yield "rational", lambda: Matrix([[Rational(1, 3), 2], [5, 7]]).gauss_jordan_solve(
        Matrix([1, Rational(-2, 9)]))
    yield "symbolic_full_rank", lambda: Matrix([[a, b], [c, d]]).gauss_jordan_solve(Matrix([x, y]))
    yield "symbols_named_tau", lambda: Matrix([[1, 0], [0, 1]]).gauss_jordan_solve(
        Matrix([tau0, tau + _tau]))
    yield "undef_named_tau", lambda: Matrix([[1, 0], [0, 2]]).gauss_jordan_solve(
        Matrix([f(x), f(y)]))
    yield "multi_rhs", lambda: eye(3).gauss_jordan_solve(Matrix([[1, 2], [3, 4], [5, 6]]))
    yield "overdetermined_consistent", lambda: Matrix([[1, 0], [0, 1], [1, 1]]).gauss_jordan_solve(
        Matrix([1, 2, 3]))
    yield "zero_rhs_columns", lambda: eye(2).gauss_jordan_solve(zeros(2, 0))
    yield "immutable", lambda: ImmutableMatrix(eye(3)).gauss_jordan_solve(ImmutableMatrix(ones(3, 1)))
    yield "sparse", lambda: MutableSparseMatrix(eye(3)).gauss_jordan_solve(MutableSparseMatrix(ones(3, 1)))
    yield "empty_square", lambda: Matrix(0, 0, []).gauss_jordan_solve(Matrix(0, 1, []))
    # Nonzero parameters: the branch that still runs the name scan.
    yield "singular_params", lambda: Matrix([[1, 2], [2, 4]]).gauss_jordan_solve(Matrix([3, 6]))
    yield "singular_params_freevar", lambda: Matrix([[1, 2, 3], [2, 4, 6]]).gauss_jordan_solve(
        Matrix([1, 2]), freevar=True)
    yield "params_collide_tau0", lambda: Matrix([[1, 1], [2, 2]]).gauss_jordan_solve(
        Matrix([tau0, 2 * tau0]))
    yield "params_collide_tau_and__tau", lambda: Matrix([[1, 1, tau], [0, 0, 0]]).gauss_jordan_solve(
        Matrix([_tau, 0]))
    yield "params_collide_undef", lambda: Matrix([[1, 1], [0, 0]]).gauss_jordan_solve(
        Matrix([f(x), 0]))
    yield "params_multi_rhs", lambda: Matrix([[1, 2], [2, 4]]).gauss_jordan_solve(
        Matrix([[1, 3], [2, 6]]))
    yield "params_zero_rows", lambda: zeros(2, 3).gauss_jordan_solve(zeros(2, 1))
    yield "wide_params", lambda: Matrix([[1, 0, 2, 0], [0, 1, 3, 0]]).gauss_jordan_solve(
        Matrix([4, 5]))
    # Exceptions and the solve() wrapper.
    yield "no_solution", lambda: Matrix([[1, 2], [2, 4]]).gauss_jordan_solve(Matrix([1, 3]))
    yield "solve_singular", lambda: Matrix([[1, 2], [2, 4]]).solve(Matrix([3, 6]))
    yield "solve_inconsistent", lambda: Matrix([[1, 2], [2, 4]]).solve(Matrix([1, 3]))
    yield "shape_mismatch", lambda: eye(2).gauss_jordan_solve(ones(3, 1))
    yield "solve_GE", lambda: eye(4).solve(ones(4, 1), method="GE")


def describe(value):
    if isinstance(value, tuple):
        return [describe(v) for v in value]
    if isinstance(value, list):
        return {"list": value}
    return {"type": type(value).__name__, "srepr": srepr(value), "shape": getattr(value, "shape", None)}


for name, case in cases():
    clear_cache()
    try:
        out = {"result": describe(case())}
    except Exception as error:  # record, do not stop
        out = {"error": type(error).__name__, "message": str(error)}
    print(json.dumps({"case": name, **out}, sort_keys=True))
sys.stdout.flush()
