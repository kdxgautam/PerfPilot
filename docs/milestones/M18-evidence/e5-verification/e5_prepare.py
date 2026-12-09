"""E5 step 1: build only the approved verification image (no measurement), then stop."""

import asyncio
import json
import sys
from pathlib import Path

sys.argv = ["e5", "check"]
exec(open("/tmp/m18/e5_verify.py").read().split("async def main")[0])
from perfpilot.cli.approvals import preparation_request, read_approval  # noqa: E402
from perfpilot.cli.tasks import get_task  # noqa: E402

APPROVAL = ROOT / "approvals" / "verify-image-2849c7f3.json"


async def go():
    s, _ = spec()
    engine = VerificationEngine()
    status = await engine.preparation_status(s)
    request = preparation_request(get_task("sympy__sympy-26063"), "verify", status, ROOT)
    granted = read_approval(APPROVAL)
    bad = sorted(k for k, v in {**request, "status": "approved"}.items() if granted.get(k) != v)
    if bad or status["prepared_key"] != "2849c7f324507325cbe9db755c1a7f49de362f5612cae08e7c93737a6ce4a164":
        raise SystemExit(f"Refused: approval mismatch {bad}")
    env = engine._environment(s)
    image_id = await env._call(env._prepare)
    after = await engine.preparation_status(s)
    print(json.dumps({"prepared_image_id": image_id, "status": after}, indent=1))


asyncio.run(go())
