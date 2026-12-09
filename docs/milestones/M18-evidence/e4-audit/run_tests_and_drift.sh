#!/bin/sh
# Diagnostic only; throwaway container, network disabled, /testbed unmodified.
set -e
cd /tmp && cp -a /testbed orig && cp -a /testbed cand
cd /tmp/cand && git -c core.hooksPath=/dev/null apply --whitespace=nowarn /audit/candidate-1.patch
PY=/opt/miniconda3/envs/testbed/bin/python
for impl in orig cand; do
  echo "== $impl: sympy doctest of solvers.py"
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c 'import sympy, sys; sys.exit(0 if sympy.doctest("sympy/matrices/solvers.py") else 1)' 2>&1 | tail -2
  echo "== $impl: sympy test of matrices/tests/test_solvers.py and core/tests/test_symbol.py"
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c 'import sympy, sys; sys.exit(0 if sympy.test("sympy/matrices/tests/test_solvers.py", "sympy/core/tests/test_symbol.py") else 1)' 2>&1 | tail -2
done
echo "== in-process repeated invocations, workload exactly as benchmarked (gc disabled, as the engine runs it)"
for impl in orig cand; do
  cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c '
import gc, sys, time
gc.disable()
from sympy import eye, ones
from sympy.core.cache import clear_cache
n = int(sys.argv[1])
times = []
for i in range(n):
    clear_cache(); t = time.perf_counter(); sol = eye(1000).solve(ones(1000, 1)); times.append(time.perf_counter() - t)
print(sys.argv[2], [round(x * 1000, 1) for x in times], "ms")
' $([ $impl = orig ] && echo 4 || echo 40) $impl
done
echo "== candidate, gc enabled"
cd /tmp/cand && PYTHONPATH=/tmp/cand $PY -c '
import time
from sympy import eye, ones
from sympy.core.cache import clear_cache
times=[]
for i in range(40):
    clear_cache(); t=time.perf_counter(); eye(1000).solve(ones(1000,1)); times.append(time.perf_counter()-t)
print("cand gc on", [round(x*1000,1) for x in times], "ms")'
