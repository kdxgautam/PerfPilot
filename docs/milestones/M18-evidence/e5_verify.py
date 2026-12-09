"""E5: one offline re-verification of E4 candidate 1 under the pre-registered configuration.

Operator script (not product code). See docs/milestones/M18-evidence/e5-verification-design.md.
Usage: e5_verify.py check | run
"""

import asyncio
import hashlib
import json
import sys
from pathlib import Path

from perfpilot.benchmarking.engine import VerificationEngine
from perfpilot.cli.tasks import build_spec

EVIDENCE = Path("docs/milestones/M18-evidence")
PATCH = EVIDENCE / "e4-16b6b8ac" / "candidate-1.patch"
ROOT = Path("artifacts/cli/e5-verification")
E5 = {"iterations": 10, "min_samples": 10, "max_samples": 10, "budget": 1500.0}


def spec():
    s = build_spec("sympy__sympy-26063", ROOT)
    recorded = s.performance.model_dump()
    s.performance = s.performance.model_copy(update=E5)
    s.cache_dir = ROOT / "baselines"
    s.environment.artifact_dir = ROOT
    return s, recorded


def patch():
    text = PATCH.read_text()
    sums = (EVIDENCE / "e4-16b6b8ac" / "SHA256SUMS").read_text()
    digest = hashlib.sha256(PATCH.read_bytes()).hexdigest()
    assert f"{digest}  candidate-1.patch" in sums, "patch digest differs from the recorded one"
    return text, digest


async def main(mode):
    s, recorded = spec()
    text, digest = patch()
    engine = VerificationEngine()
    status = await engine.preparation_status(s)
    config = {
        "patch_sha256": digest,
        "recorded_performance": recorded,
        "e5_performance": s.performance.model_dump(),
        "policy": s.policy.model_dump(mode="json"),
        "preparation_status": status,
    }
    print(json.dumps(config, indent=1, default=str))
    if mode != "run":
        return
    if status.get("would_prepare") or not status.get("prepared_present", True):
        raise SystemExit("Refused: the prepared verification image is absent; nothing is built")
    result = await engine.verify_candidate(s, text, refresh_baseline=True)
    out = result.model_dump(mode="json")
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / "e5-result.json").write_text(json.dumps({"config": config, "result": out}, indent=1, default=str))
    c = out["comparison"]
    print(json.dumps({k: c[k] for k in ("verdict", "reasons", "speedup", "observed_speedup_band")}, indent=1))


asyncio.run(main(sys.argv[1]))
