"""Operator approval helper for one pending live manifest (registered or custom task).

Usage: uv run python docs/milestones/M19-evaluation/approve_manifest.py MANIFEST LLM_CAP SIE_CAP

It keeps a pending backup, lowers each cumulative ceiling to current exposure (settled plus
every unresolved reservation) plus this run's allowance, never raising any ceiling, and marks
the manifest approved. It changes no identity field, and it validates the result with the same
manifest model the CLI uses. It sends nothing: the paid run starts only with
`perfpilot optimize ... --live --approval MANIFEST`, which repeats every identity, catalog,
budget and single-use check before consuming the manifest.
"""

import json
import math
import shutil
import sys
from pathlib import Path

from perfpilot.evaluation.authorization import (
    CustomLiveAuthorization,
    LiveAuthorization,
    llm_exposure,
    retrieval_reservation,
    sie_budget_readonly,
)

manifest, llm_cap, sie_cap = Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
data = json.loads(manifest.read_text())
assert data["authorization_status"] == "pending_operator_approval", "already approved"
assert abs(data["llm_run_usd"] - llm_cap) < 1e-9, "the preflight used a different LLM cap"
backups = Path("artifacts/backups")
backups.mkdir(parents=True, exist_ok=True)
shutil.copy(manifest, backups / f"{data['authorization_id'][:8]}-pending.json")
store = Path(data.get("retrieval_store") or "artifacts/retrieval")
llm = llm_exposure(Path("artifacts/llm-ledger.sqlite"))
sie = sie_budget_readonly(store)
tokens, _ = retrieval_reservation(data["max_searches"])


def up(value: float) -> float:
    return math.ceil(value * 1e6) / 1e6


data.update(
    authorization_status="approved",
    llm_cumulative_usd=min(data["llm_cumulative_usd"], up(llm + llm_cap)),
    sie_cumulative_usd=min(
        data["sie_cumulative_usd"], up(float(sie["settled_plus_reserved_usd"]) + sie_cap)
    ),
    sie_token_limit=min(data["sie_token_limit"], int(sie["conservative_input_tokens"]) + tokens),
    sie_request_limit=min(
        data["sie_request_limit"], int(sie["http_attempts"]) + 2 * data["max_searches"] * 3
    ),
)
identity = {k: v for k, v in json.loads(manifest.read_text()).items() if "cumulative" not in k}
changed = {
    k
    for k, v in identity.items()
    if data[k] != v and k not in {"authorization_status", "sie_token_limit", "sie_request_limit"}
}
assert not changed, f"identity fields changed: {sorted(changed)}"
model = (
    CustomLiveAuthorization if data["kind"].startswith("perfpilot_custom") else LiveAuthorization
)
model.model_validate(data)
manifest.write_text(json.dumps(data, indent=2) + "\n")
keys = (
    "authorization_id",
    "task",
    "provider",
    "model",
    "reasoning",
    "investigation_policy",
    "fresh_baseline",
    "llm_run_usd",
    "llm_cumulative_usd",
    "sie_cumulative_usd",
)
print(
    json.dumps(
        {k: data.get(k) for k in keys}
        | {"llm_exposure": llm, "sie_exposure": sie["settled_plus_reserved_usd"]},
        indent=1,
    )
)
