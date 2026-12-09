#!/bin/sh
# Runs inside a throwaway container of the original task image (network disabled).
# /audit is mounted read-only; nothing in /testbed is modified.
set -e
cd /tmp
cp -a /testbed orig
cp -a /testbed cand
cd /tmp/cand && git -c core.hooksPath=/dev/null apply --whitespace=nowarn /audit/candidate-1.patch && cd /tmp
PY=/opt/miniconda3/envs/testbed/bin/python
echo "== patch applied: $(cd /tmp/cand && git diff --stat | tail -1)"
for impl in orig cand; do
  (cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c 'import sympy, sys; assert sympy.__file__.startswith(sys.argv[1]), sympy.__file__' /tmp/$impl \
   && PYTHONPATH=/tmp/$impl PYTHONHASHSEED=0 $PY /audit/differential.py > /tmp/$impl.jsonl)
done
if cmp -s /tmp/orig.jsonl /tmp/cand.jsonl; then echo "== differential: IDENTICAL ($(wc -l < /tmp/orig.jsonl) cases)"; else echo "== differential: DIFFERENT"; diff /tmp/orig.jsonl /tmp/cand.jsonl; fi
cat /tmp/cand.jsonl
echo "== workload result comparison (eye(1000).solve(ones(1000,1)))"
for impl in orig cand; do
  (cd /tmp/$impl && PYTHONPATH=/tmp/$impl $PY -c '
import time, hashlib
from sympy import eye, ones, srepr, Matrix
from sympy.core.cache import clear_cache
clear_cache(); t=time.perf_counter(); sol = eye(1000).solve(ones(1000, 1)); dt=time.perf_counter()-t
print(type(sol).__name__, sol.shape, sol == ones(1000,1), hashlib.sha256(srepr(sol).encode()).hexdigest()[:16], f"{dt:.3f}s")
times=[]
for i in range(3):
    clear_cache(); t=time.perf_counter(); eye(1000).solve(ones(1000,1)); times.append(round(time.perf_counter()-t,4))
print("consecutive invocations in one process:", times)
')
done
echo "== doctests and solver tests on the candidate (diagnostic only)"
cd /tmp/cand && PYTHONPATH=/tmp/cand $PY -m pytest -q -p no:cacheprovider --doctest-modules sympy/matrices/solvers.py sympy/matrices/tests/test_solvers.py sympy/core/tests/test_symbol.py 2>&1 | tail -3
