import sys

sys.path.insert(0, "/testbed/src")
from calculation import total

assert total([1, 2, 3]) == 6
print("correct")
