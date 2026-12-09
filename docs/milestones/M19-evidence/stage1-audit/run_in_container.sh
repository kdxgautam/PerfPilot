#!/bin/sh
# Diagnostic only: throwaway container of the original task image, network disabled.
# /audit is mounted read-only and /testbed is not modified.
set -e
cd /tmp && cp -a /testbed orig && cp -a /testbed cand
cd /tmp/cand && git -c core.hooksPath=/dev/null apply --whitespace=nowarn /audit/candidate-2.patch
echo "== patch applied: $(git diff --stat | tail -1)"
PY=/opt/miniconda3/envs/testbed/bin/python
for impl in orig cand; do
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl PYTHONHASHSEED=0 $PY -c 'import sympy,sys; assert sympy.__file__.startswith(sys.argv[1])' /tmp/$impl
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl PYTHONHASHSEED=0 $PY /audit/differential.py > /tmp/$impl.jsonl
done
if cmp -s /tmp/orig.jsonl /tmp/cand.jsonl; then echo "== differential: IDENTICAL ($(wc -l < /tmp/orig.jsonl) cases)"; else echo "== differential: DIFFERENT"; diff /tmp/orig.jsonl /tmp/cand.jsonl | head -40; fi
echo "== errors recorded (identical on both sides when IDENTICAL): $(grep -c '"error"' /tmp/cand.jsonl)"
echo "== workload result"
for impl in orig cand; do
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c '
import hashlib, time
from sympy import eye, ones, srepr
from sympy.core.cache import clear_cache
clear_cache(); t = time.perf_counter(); sol = eye(1000).solve(ones(1000, 1)); dt = time.perf_counter() - t
print(type(sol).__name__, sol.shape, sol == ones(1000, 1), hashlib.sha256(srepr(sol).encode()).hexdigest()[:16], f"{dt:.3f}s")'
done
echo "== SymPy test runner (diagnostic only)"
for impl in orig cand; do
  echo "-- $impl"
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c '
import sympy, sys
ok = sympy.doctest("sympy/core/symbol.py", "sympy/matrices/repmatrix.py")
ok = sympy.test("sympy/core/tests/test_symbol.py", "sympy/matrices/tests/test_repmatrix.py",
    "sympy/matrices/tests/test_immutable.py", "sympy/matrices/tests/test_sparse.py",
    "sympy/matrices/tests/test_solvers.py", "sympy/matrices/tests/test_matrices.py",
    "sympy/matrices/tests/test_matrixbase.py", "sympy/solvers/tests/test_solveset.py") and ok
sys.exit(0 if ok else 1)' 2>&1 | grep -E "tests finished|passed|failed|Error" | tail -4
done
