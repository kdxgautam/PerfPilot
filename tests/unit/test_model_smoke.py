"""M18 compatibility smoke tool. The catalog, ledgers exposure and model client are fakes; the
real adapter, schemas, reference registry and patch check run unchanged."""

import difflib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_superlinked_provider import Raw, completion, contract, entry, tool_call

from perfpilot.agents.combined_budget import CombinedCeiling
from perfpilot.agents.superlinked_provider import SuperlinkedProvider
from perfpilot.cli import app
from perfpilot.cli.codes import ExitCode
from perfpilot.cli.settings import resolve_paths
from perfpilot.cli.smoke import SmokeRuntime
from perfpilot.evaluation.smoke import (
    SYNTHETIC_PATH,
    SYNTHETIC_SOURCE,
    SmokeAuthorization,
    SyntheticTools,
    model_cap,
    smoke_contract,
    validate_patch,
)
from perfpilot.schemas.optimization import Hypothesis, InvestigationResult

GLM = "zai-org/GLM-5.4"
FASTER = SYNTHETIC_SOURCE.replace(
    "    result = []\n    for value in sorted(values):\n        if value not in result:\n"
    "            result.append(value)\n    return result\n",
    "    return sorted(set(values))\n",
)
PATCH = f"diff --git a/{SYNTHETIC_PATH} b/{SYNTHETIC_PATH}\n" + "".join(
    difflib.unified_diff(
        SYNTHETIC_SOURCE.splitlines(True),
        FASTER.splitlines(True),
        f"a/{SYNTHETIC_PATH}",
        f"b/{SYNTHETIC_PATH}",
    )
)
SECRET = "PRIVATE-REASONING-TEXT"


def glm_entry():
    return entry(name=GLM, capabilities={"tools": True, "grammar": ["json_schema"]})


def contracts():
    from perfpilot.agents.model_contract import catalog_digest

    return {
        contract().model: contract(),
        GLM: contract(
            model=GLM,
            reasoning_effort=None,
            structured_reasoning_effort=None,
            max_output_tokens=32_768,
            price_basis="operator_ceiling",
            input_usd_per_million=3.0,
            output_usd_per_million=9.0,
            price_source="Operator ceiling, about 2x the Z.ai direct price",
            catalog_digest=catalog_digest(glm_entry()),
        ),
    }


class ScriptClient:
    """Plays a well-behaved model: the two-step investigation, then a candidate patch."""

    def __init__(self, credits="20"):
        self.calls = []
        self.credits = credits
        self.closed = False
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(with_raw_response=SimpleNamespace(create=self.create))
        )

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        messages = kwargs["messages"]
        text = json.dumps(messages)
        headers = {"X-SIE-Credits-Debited": self.credits}
        if "response_format" in kwargs:
            if kwargs["response_format"]["json_schema"]["name"] == "investigationresult":
                fn = re.search(r"FN-[0-9a-f]{6}-\d{3}", text)[0]
                src = re.search(r"SRC-[0-9a-f]{6}-\d{3}", text)[0]
                body = InvestigationResult(
                    bottleneck="quadratic membership test",
                    observations=["list membership inside a loop"],
                    hypotheses=[
                        Hypothesis(
                            id="h1",
                            observation="value not in result scans a list",
                            mechanism="O(n*k) list scans",
                            risk="",
                            function_ids=[fn],
                            chunk_ids=[src],
                        )
                    ],
                    uncertainty="",
                    termination_reason="sufficient_evidence",
                ).model_dump()
            else:
                body = {
                    "hypothesis_id": "h1",
                    "rationale": "set removes the scan",
                    "patch_lines": PATCH.split("\n")[:-1],
                    "preservation": "same ordering and values",
                    "risks": "",
                }
            return Raw(
                completion(content=json.dumps(body), prompt=900, completion_tokens=150), headers
            )
        tools_seen = sum(1 for m in messages if m["role"] == "tool")
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        tools_after_prompt = sum(1 for m in messages[last_user:] if m["role"] == "tool")
        candidate = "CandidateProposal" in messages[0]["content"]
        if candidate:
            step = [("read_source", "source_ref", r"SRC-[0-9a-f]{6}-\d{3}")]
        else:
            step = [
                ("get_profile", "runtime_id", r"FN-[0-9a-f]{6}-\d{3}"),
                ("read_source", "source_ref", r"SRC-[0-9a-f]{6}-\d{3}"),
            ]
        if tools_after_prompt < len(step):
            name, key, pattern = step[tools_after_prompt]
            source = messages[-1]["content"] if tools_seen else messages[0]["content"]
            ref = re.search(pattern, source)[0]
            response = completion(
                calls=[tool_call(f"c{len(self.calls)}", name, json.dumps({key: ref}))],
                finish="tool_calls",
                prompt=700,
                completion_tokens=40,
            )
            response.choices[0].message.reasoning_content = SECRET
            return Raw(response, headers)
        return Raw(completion(content="ready", prompt=700, completion_tokens=10), headers)

    async def close(self):
        self.closed = True


class Smoke:
    def __init__(self, tmp_path, credits="20"):
        self.paths = resolve_paths(tmp_path)
        self.catalog = {contract().model: entry(), GLM: glm_entry()}
        self.clients = []
        self.credits = credits
        self.contract_files = []
        for name, c in contracts().items():
            path = tmp_path / f"{name.split('/')[-1]}.json"
            path.write_text(c.model_dump_json())
            self.contract_files.append(path)
        self.rt = SmokeRuntime(
            paths=self.paths,
            model_catalog=self.model_catalog,
            make_provider=self.make_provider,
            llm_exposure=lambda ledger: 2.2,
            provider_exposure=lambda ledger, provider: 0.0,
            sie_budget=lambda store: {"settled_plus_reserved_usd": 1.1},
        )

    async def model_catalog(self, paths, model):
        return self.catalog.get(model)

    def make_provider(self, paths, auth):
        def make(c, run_usd):
            client = ScriptClient(self.credits)
            self.clients.append(client)
            return SuperlinkedProvider(
                "offline",
                c,
                combined=CombinedCeiling(
                    paths.retrieval / "index.sqlite", paths.ledger, auth.superlinked_combined_usd
                ),
                ledger=paths.ledger,
                run_limit=run_usd,
                cumulative_limit=auth.llm_cumulative_usd,
                client=client,
            )

        return make

    def main(self, capsys, *argv):
        code = app.main(
            ["models", "smoke", *argv, "--json", "--root", str(self.paths.root)], live=self.rt
        )
        lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
        return code, lines[-1]["result"]

    def prepare(self, capsys, files=None):
        args = [a for f in (files or self.contract_files) for a in ("--model-contract", str(f))]
        return self.main(capsys, *args)


def approve(path):
    data = json.loads(Path(path).read_text())
    data["authorization_status"] = "approved"
    Path(path).write_text(json.dumps(data))
    return path


def test_preflight_writes_a_bounded_pending_manifest_without_clients(tmp_path, capsys):
    smoke = Smoke(tmp_path)
    code, out = smoke.prepare(capsys)
    assert code == ExitCode.REFUSED, out
    auth = SmokeAuthorization.model_validate_json(
        Path(out["approval_request"]["manifest"]).read_text()
    )
    assert [m.contract.model for m in auth.models] == [contract().model, GLM]
    assert [m.contract.max_output_tokens for m in auth.models] == [4096, 32_768]
    assert (
        auth.mode == "full"
        and auth.total_usd <= 2.0
        and auth.llm_cumulative_usd == pytest.approx(2.2 + auth.total_usd)
    )
    assert auth.models[1].contract.price_basis == "operator_ceiling"
    assert smoke.clients == []


def test_approved_smoke_runs_once_and_writes_sanitized_evidence(tmp_path, capsys):
    smoke = Smoke(tmp_path)
    _, out = smoke.prepare(capsys)
    manifest = approve(out["approval_request"]["manifest"])
    code, result = smoke.main(capsys, "--approval", manifest)
    assert code == ExitCode.OK, result
    evidence = Path(result["evidence"]).read_text()
    assert SECRET not in evidence and "offline" not in evidence
    document = json.loads(evidence)
    first = document["models"][0]
    assert first["status"] == "completed"
    assert first["phases"]["investigation"]["reference_problems"] == []
    assert first["phases"]["candidate"]["patch_problems"] == []
    assert [t["tool"] for t in first["tool_trace"]] == ["get_profile", "read_source", "read_source"]
    assert all(b["settlement"] == "credits_header" for b in first["billing"])
    assert first["billing"][0]["reasoning_chars"] == len(SECRET)
    # The replayed reasoning reached the provider on the next tool round.
    assert smoke.clients[0].calls[1]["messages"][1]["reasoning_content"] == SECRET
    assert document["summary"][0]["actual_usd"] == pytest.approx(first["requests"] * 0.0002)
    code, result = smoke.main(capsys, "--approval", manifest)
    assert code == ExitCode.REFUSED and "already consumed" in result["error"]


def test_catalog_drift_refuses_before_consumption(tmp_path, capsys):
    smoke = Smoke(tmp_path)
    _, out = smoke.prepare(capsys)
    manifest = approve(out["approval_request"]["manifest"])
    smoke.catalog[GLM] = {**glm_entry(), "revision": "new"}
    code, result = smoke.main(capsys, "--approval", manifest)
    assert code == ExitCode.REFUSED and "catalog contract changed" in result["error"]
    assert smoke.clients == []
    assert not list((smoke.paths.artifacts / "smoke" / "authorizations").glob("*.consumed.json"))


def test_unapproved_or_edited_manifests_are_refused(tmp_path, capsys):
    smoke = Smoke(tmp_path)
    _, out = smoke.prepare(capsys)
    manifest = Path(out["approval_request"]["manifest"])
    code, result = smoke.main(capsys, "--approval", str(manifest))
    assert code == ExitCode.REFUSED and "not approved" in result["error"]
    data = json.loads(manifest.read_text())
    data.update(authorization_status="approved", total_usd=5.0)
    manifest.write_text(json.dumps(data))
    code, result = smoke.main(capsys, "--approval", str(manifest))
    assert code == ExitCode.REFUSED and "Invalid smoke authorization" in result["error"]
    assert smoke.clients == []


def test_a_charge_above_the_ceiling_price_stops_the_whole_smoke(tmp_path, capsys):
    smoke = Smoke(tmp_path, credits="5000")  # $0.05 per request: far above the contract price
    _, out = smoke.prepare(capsys)
    code, result = smoke.main(capsys, "--approval", approve(out["approval_request"]["manifest"]))
    assert code == ExitCode.INCONCLUSIVE
    assert len(result["summary"]) == 1 and result["summary"][0]["stop"] is True
    assert len(smoke.clients) == 1 and smoke.clients[0].calls  # second model never constructed


def test_caps_above_the_smoke_total_are_refused(tmp_path, capsys):
    smoke = Smoke(tmp_path)
    expensive = contracts()[GLM].model_copy(
        update={"input_usd_per_million": 40.0, "output_usd_per_million": 200.0}
    )
    path = tmp_path / "expensive.json"
    path.write_text(expensive.model_dump_json())
    code, result = smoke.prepare(capsys, [path])
    assert code == ExitCode.REFUSED and "above the approved $2.00" in result["error"]


def test_caps_cover_two_worst_case_requests():
    glm = smoke_contract(contracts()[GLM])
    assert glm.max_output_tokens == 32_768
    assert model_cap(glm) >= 2 * glm.reservation_usd(48 * 1024)


def test_patch_validation_is_confined_to_the_synthetic_file():
    assert validate_patch(PATCH) == []
    assert validate_patch(PATCH.replace(SYNTHETIC_PATH, "src/perfpilot/cli/app.py"))
    broken = PATCH.replace("-    result = []", "-    output = []")
    assert "does not apply" in validate_patch(broken)[0]


def test_host_reference_validation_requires_exposed_content():
    tools = SyntheticTools()
    hypothesis = Hypothesis(
        id="h",
        observation="o",
        mechanism="m",
        risk="",
        function_ids=[tools.fn],
        chunk_ids=[tools.src],
    )
    result = InvestigationResult(
        bottleneck="b",
        observations=[],
        hypotheses=[hypothesis],
        uncertainty="",
        termination_reason="",
    )
    assert [p.split(":")[0] for p in tools.validate(result)] == [
        "REF_NOT_CONTENT_EXPOSED",
        "REF_NOT_CONTENT_EXPOSED",
    ]
    foreign = hypothesis.model_copy(update={"function_ids": ["FN-abcdef-001"]})
    assert tools.validate(result.model_copy(update={"hypotheses": [foreign]}))


def test_candidate_only_smoke_rebuilds_and_validates_the_line_patch(tmp_path, capsys):
    from perfpilot.evaluation.smoke import scenario_sha256

    smoke = Smoke(tmp_path)
    code, out = smoke.main(
        capsys,
        "--candidate-only",
        *[a for f in smoke.contract_files for a in ("--model-contract", str(f))],
    )
    assert code == ExitCode.REFUSED
    manifest = Path(out["approval_request"]["manifest"])
    auth = SmokeAuthorization.model_validate_json(manifest.read_text())
    assert auth.mode == "candidate" and auth.scenario_sha256 == scenario_sha256("candidate")
    assert auth.scenario_sha256 != scenario_sha256("full")
    code, result = smoke.main(capsys, "--approval", str(approve(manifest)))
    assert code == ExitCode.OK, result
    document = json.loads(Path(result["evidence"]).read_text())
    for record in document["models"]:
        assert list(record["phases"]) == ["candidate"]
        phase = record["phases"]["candidate"]
        assert phase["patch_valid"] and phase["patch_problems"] == []
        assert phase["patch_lines"] == len(PATCH.split("\n")) - 1
        assert phase["output_tokens"] > 0 and phase["requests"] == record["requests"]
        assert phase["result"]["patch"] == PATCH
    final = smoke.clients[0].calls[-1]
    assert "patch_lines" in final["response_format"]["json_schema"]["schema"]["properties"]
    assert all(row["patch_valid"] for row in result["summary"])
    code, result = smoke.main(capsys, "--approval", str(manifest), "--candidate-only")
    assert code == ExitCode.REFUSED


def test_historical_smoke_manifests_still_load():
    root = Path(__file__).resolve().parents[2] / "docs" / "milestones" / "M18-evidence"
    paths = sorted(root.glob("smoke-*/authorization.json"))
    modes = [SmokeAuthorization.model_validate_json(p.read_text()).mode for p in paths]
    assert modes[:2] == ["full", "full"] and set(modes) <= {"full", "candidate"}
