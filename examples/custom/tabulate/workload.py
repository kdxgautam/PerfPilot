"""Trusted workload for python-tabulate: format a mixed-type table in common styles.

Imported from the repository root inside the container. setup() builds the rows once per
sample so only formatting is timed.
"""

from tabulate import tabulate

ROWS: list[list[object]] = []
HEADERS = ["id", "name", "price", "ratio", "count", "flag", "note", "code"]
FORMATS = ("simple", "grid", "pipe", "github")


def setup():
    ROWS[:] = [
        [
            i,
            f"item-{i:05d}",
            f"{i * 1.37:.2f}",
            i / 7,
            str(i * 13 % 9973),
            i % 3 == 0,
            None if i % 11 == 0 else "ok" * (i % 4),
            f"0x{i:04x}",
        ]
        for i in range(3000)
    ]


def workload():
    for style in FORMATS:
        tabulate(ROWS, headers=HEADERS, tablefmt=style, floatfmt=".3f")
