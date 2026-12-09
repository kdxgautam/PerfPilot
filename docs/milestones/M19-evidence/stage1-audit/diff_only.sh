#!/bin/sh
set -e
cd /tmp && cp -a /testbed orig && cp -a /testbed cand
cd /tmp/cand && git -c core.hooksPath=/dev/null apply --whitespace=nowarn /audit/$1
PY=/opt/miniconda3/envs/testbed/bin/python
for impl in orig cand; do cd /tmp/$impl && PYTHONPATH=/tmp/$impl PYTHONHASHSEED=0 $PY /audit/differential.py > /tmp/$impl.jsonl; done
if cmp -s /tmp/orig.jsonl /tmp/cand.jsonl; then echo "$1: IDENTICAL ($(wc -l < /tmp/orig.jsonl) cases)"; else echo "$1: DIFFERENT"; diff /tmp/orig.jsonl /tmp/cand.jsonl | cut -c1-260; fi
