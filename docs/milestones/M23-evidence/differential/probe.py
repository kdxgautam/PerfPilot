"""Render many tables with one tabulate copy and print the outputs (or exact errors) as JSON."""

import json
import random
import sys

sys.path.insert(0, sys.argv[1])
import tabulate as tb  # noqa: E402

rng = random.Random(20261212)
values = [None, "", "x", "  padded ", "multi\nline", "a\nlonger line", 0, -1, 3.14159, 1e10,
          "1,234", "12.5", "True", True, "日本語", "é", "\x1b[31mred\x1b[0m", "0042", " ", "-"]
formats = sorted(tb.tabulate_formats)
aligns = [None, "left", "right", "center", "decimal", "global"]
cases = []
for n in range(4000):
    cols = rng.randint(1, 5)
    rows = [[rng.choice(values) for _ in range(cols)] for _ in range(rng.randint(0, 6))]
    kwargs = {"tablefmt": rng.choice(formats)}
    if rng.random() < 0.5:
        kwargs["headers"] = rng.choice(["firstrow", "keys", [f"h{i}" * rng.randint(1, 3) for i in range(cols)]])
    if rng.random() < 0.4:
        kwargs["stralign"] = rng.choice([None, "left", "right", "center"])
    if rng.random() < 0.4:
        kwargs["numalign"] = rng.choice([None, "left", "right", "center", "decimal"])
    if rng.random() < 0.3:
        kwargs["colalign"] = [rng.choice(aligns) for _ in range(cols)]
    if rng.random() < 0.2:
        kwargs["maxcolwidths"] = rng.choice([4, 8, [3] * cols])
    if rng.random() < 0.2:
        kwargs["disable_numparse"] = True
    if rng.random() < 0.15:
        kwargs["missingval"] = "?"
    try:
        out = {"ok": tb.tabulate(rows, **kwargs)}
    except Exception as error:
        out = {"error": type(error).__name__, "message": str(error)}
    cases.append({"n": n, "kwargs": {k: v for k, v in kwargs.items()}, "rows": rows, "out": out})
print(json.dumps(cases, default=repr))
