"""Controlled CPU work and call graph, independent of benchmark timing fixtures."""

import json
import os
import subprocess
import sys
import time

from iniconfig import IniConfig
from src.profile_other import same_name as other_same_name


def cheap(value):
    return value % 97


def cpu_work():
    total = 0
    for value in range(200000):
        total += cheap(value)
    return total


def recursive(depth):
    return recursive(depth - 1) + 1 if depth else 0


def mutual_a(depth):
    return mutual_b(depth - 1) + 1 if depth else 0


def mutual_b(depth):
    return mutual_a(depth - 1) + 1 if depth else 0


def same_name(value):
    return value + 1


def native_work():
    return sorted(range(20000, 0, -1))


def wrapper():
    value = cpu_work()
    assert recursive(8) == 8
    assert mutual_a(8) == 8
    assert same_name(1) == 2 and other_same_name(1) == 3
    assert native_work()[0] == 1
    json.dumps({"result": value})
    IniConfig("fixture.ini", data="[section]\nkey=value\n")
    return value


def failure():
    wrapper()
    raise RuntimeError("deliberate profiling failure")


def sleeper():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    print("PROFILE_CHILD", child.pid, os.getpid(), flush=True)
    time.sleep(120)
