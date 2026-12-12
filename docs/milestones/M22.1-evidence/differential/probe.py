"""Run every probe expression through one jmespath copy and print canonical results as JSON.

Invoked twice inside the run's image (network disabled): once with the original source and
once with the accepted candidate applied to a separate copy. The host compares the outputs.
"""

import json
import random
import sys
import threading

sys.path.insert(0, sys.argv[1])
import jmespath  # noqa: E402
from jmespath import exceptions, parser  # noqa: E402


def outcome(fn):
    try:
        return {"ok": fn()}
    except Exception as error:  # compare type and message exactly
        return {"error": type(error).__name__, "message": str(error)}


def _name(value):
    return f"<{type(value).__module__}.{type(value).__name__}>"  # no memory address


def canonical(value):
    return json.loads(json.dumps(value, sort_keys=True, default=_name))


cases = []
for name in sorted(__import__("os").listdir(sys.argv[2])):
    if not name.endswith(".json"):
        continue
    for group in json.load(open(f"{sys.argv[2]}/{name}", encoding="utf-8")):
        for case in group["cases"]:
            cases.append((name, case["expression"], group["given"]))

# Deterministic random token soup: valid and invalid expressions to exercise error paths.
atoms = ["foo", "bar", "`1`", "'x'", "@", "*", "[0]", "[*]", "[]", "[?a==`1`]", "{a: b}",
         "[a, b]", "length(@)", "&a", "!", "&&", "||", "|", ".", "==", "<", "(", ")", "[", "]",
         "{", "}", ",", ":", "1", "-1", "\"q\"", "[::2]", "sort_by(@, &a)", "@.a"]
rng = random.Random(20261212)
for _ in range(6000):
    cases.append(("fuzz", "".join(rng.choice(atoms) for _ in range(rng.randint(1, 8))),
                  {"foo": {"bar": [1, 2, {"a": 1, "b": 2}]}, "a": 1, "b": [3, 1, 2]}))

results = []
for source, expression, given in cases:
    parsed = outcome(lambda: canonical(parser.Parser().parse(expression).parsed))
    searched = outcome(lambda: canonical(jmespath.search(expression, given)))
    results.append({"source": source, "expression": expression, "parse": parsed,
                    "search": searched})


# A subclass that overrides one handler must still dispatch to its own method.
class Custom(parser.Parser):
    def _token_nud_literal(self, token):
        return {"type": "literal", "children": [], "value": "OVERRIDDEN"}


# Unique expressions bypass jmespath's module-level parse cache.
subclass = {
    "custom": outcome(lambda: Custom().parse("`424242`").parsed),
    "base_after_custom": outcome(lambda: parser.Parser().parse("`434343`").parsed),
    "custom_again": outcome(lambda: Custom().parse("`444444`").parsed),
}

# Concurrent first use from several threads must give identical ASTs.
seen, errors = [], []


def worker():
    try:
        seen.append(json.dumps(parser.Parser().parse("foo[?a > `1`].{x: b, y: c[0]}").parsed,
                               sort_keys=True))
    except Exception as error:
        errors.append(repr(error))


threads = [threading.Thread(target=worker) for _ in range(16)]
[t.start() for t in threads]
[t.join() for t in threads]

print(json.dumps({
    "cases": results,
    "subclass": canonical(subclass),
    "threads": {"distinct_results": len(set(seen)), "errors": errors},
    "parse_error_type": exceptions.ParseError.__name__,
}))
