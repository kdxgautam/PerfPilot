import asyncio
import hashlib
import io
import json
import shutil
import signal
import subprocess
import sys
import time
from importlib.metadata import entry_points
from pathlib import Path
from types import SimpleNamespace

import pytest

from perfpilot.cli import app, execute
from perfpilot.cli.codes import ExitCode, workflow_exit
from perfpilot.cli.output import Reporter, describe, sanitize
from perfpilot.execution.artifacts import ArtifactManager
from perfpilot.schemas.benchmarking import Verdict
from perfpilot.schemas.optimization import Attempt, WorkflowResult

BUNDLE = Path("demo/evidence")
RUNS = {
    "sympy__sympy-26063": "54de8f1810c8407a857af5d24ebda584",
    "sympy__sympy-26710": "390e00e607794e4daa0d4c572b6486c1",
    "sympy__sympy-24884": "3811b7d923584dc2954fab09e17a390f",
}
FIXTURE = "algorithmic-fixture-v2"
SYMPY = "sympy__sympy-26063"
READY = {
    "original_present": True,
    "original_image_id": "sha256:" + "1" * 64,
    "prepared_key": "2" * 64,
    "prepared_present": True,
}
MISSING = {**READY, "prepared_present": False}


def forbidden(*args, **kwargs):
    raise AssertionError("engine must not be called")


def runtime(tmp_path, **overrides):
    async def status(spec, purpose):
        return READY

    values = {
        "root": tmp_path / "cli",
        "preparation_status": status,
        "verify_candidate": forbidden,
        "profile_workload": forbidden,
        "build_index": forbidden,
        "make_provider": forbidden,
        "run_optimization": forbidden,
    }
    values.update(overrides)
    return execute.Runtime(**values)


def run(argv, rt, capsys):
    code = app.main(argv, runtime=rt)
    out, err = capsys.readouterr()
    return code, out, err


def jsonl(out):
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def check(verdict, *, passed=5, failed=0):
    return SimpleNamespace(
        verification_id="v" * 32,
        patch_digest="d" * 64,
        comparison=SimpleNamespace(
            verdict=verdict,
            reasons=[verdict.value],
            speedup=1.2,
            observed_speedup_band=(1.1, 1.3),
            runtime_reduction_percent=16.0,
        ),
        policy=SimpleNamespace(minimum_speedup=1.05),
        baseline=SimpleNamespace(
            valid=True,
            cache_hit=True,
            correctness=SimpleNamespace(passed=passed),
            performance=SimpleNamespace(median=1.0, cv=0.01),
        ),
        correctness=SimpleNamespace(passed=passed, failed=failed, errors=0),
        performance=SimpleNamespace(median=0.8, cv=0.01, reliable=True),
        artifacts={"report": "report.json"},
    )


def patch_file(tmp_path):
    path = tmp_path / "candidate.diff"
    path.write_text("diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n")
    return path


# Entry point and argument validation


def test_console_script_is_registered():
    [script] = [e for e in entry_points(group="console_scripts") if e.name == "perfpilot"]
    assert script.value == "perfpilot.cli:main"


def test_module_help_documents_exit_codes():
    done = subprocess.run(
        [sys.executable, "-m", "perfpilot.cli", "--help"], capture_output=True, text=True
    )
    assert done.returncode == 0
    assert "130 interrupted" in done.stdout and "5  refused" in done.stdout


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["optimize"],
        ["verify", "--task", FIXTURE],
        ["replay", "--task", SYMPY, "--instant", "--speed", "2"],
        ["replay", "--task", SYMPY, "--speed", "0"],
        ["replay", "--task", SYMPY, "--max-gap", "-1"],
        ["replay"],
    ],
)
def test_invalid_arguments_exit_2(argv, tmp_path):
    with pytest.raises(SystemExit) as raised:
        app.main(argv, runtime=runtime(tmp_path))
    assert raised.value.code == ExitCode.USAGE


def test_unknown_task_is_usage_error(tmp_path, capsys):
    code, out, _ = run(["optimize", "--task", "../etc", "--json"], runtime(tmp_path), capsys)
    assert code == ExitCode.USAGE
    assert jsonl(out)[-1]["type"] == "result"


def test_verify_rejects_missing_and_symlinked_patch(tmp_path, capsys):
    rt = runtime(tmp_path)
    assert run(["verify", "--task", FIXTURE, "--patch", str(tmp_path / "x")], rt, capsys)[0] == 2
    target = patch_file(tmp_path)
    link = tmp_path / "link.diff"
    link.symlink_to(target)
    assert run(["verify", "--task", FIXTURE, "--patch", str(link)], rt, capsys)[0] == 2


def test_tasks_lists_explicit_allowlist(tmp_path, capsys):
    code, out, _ = run(["tasks", "--json"], runtime(tmp_path), capsys)
    rows = jsonl(out)[-1]["result"]["tasks"]
    assert code == 0
    assert [r["id"] for r in rows] == [FIXTURE, *RUNS]
    assert [r["offline_optimize"] for r in rows] == [True, False, False, False]
    assert not any(r["live_optimize"] for r in rows)


# Authorization and prerequisite refusals


def test_live_optimize_is_refused_for_unauthorized_tasks_before_any_call(tmp_path, capsys):
    from perfpilot.cli.live import LiveRuntime
    from perfpilot.cli.settings import resolve_paths

    live = LiveRuntime(
        paths=resolve_paths(tmp_path),
        image_status=forbidden,
        metadata=forbidden,
        snapshot=forbidden,
        build_index=forbidden,
        make_search=forbidden,
        make_model=forbidden,
        run_optimization=forbidden,
    )
    code = app.main(["optimize", "--task", FIXTURE, "--live", "--json"], live=live)
    out = capsys.readouterr().out
    assert code == ExitCode.REFUSED
    assert "only for sympy__sympy-26063" in jsonl(out)[-1]["result"]["error"]


def test_offline_sympy_optimize_is_refused(tmp_path, capsys):
    code, _, err = run(["optimize", "--task", SYMPY], runtime(tmp_path), capsys)
    assert code == ExitCode.REFUSED and "scripted responses" in err


def test_sympy_preparation_requires_matching_approval(tmp_path, capsys):
    async def status(spec, purpose):
        return MISSING

    async def verify(spec, patch, refresh):
        return check(Verdict.ACCEPTED)

    rt = runtime(tmp_path, preparation_status=status, verify_candidate=forbidden)
    patch = str(patch_file(tmp_path))
    code, out, _ = run(["verify", "--task", SYMPY, "--patch", patch, "--json"], rt, capsys)
    request = jsonl(out)[-1]["result"]["approval_request"]
    assert code == ExitCode.REFUSED
    assert request["status"] == "pending_operator_approval"
    assert request["prepared_key"] == MISSING["prepared_key"]
    assert request["artifact_root"] == str(tmp_path / "cli" / SYMPY)

    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({**request, "status": "approved", "prepared_key": "3" * 64}))
    args = ["verify", "--task", SYMPY, "--patch", patch, "--approval", str(approval), "--json"]
    code, out, _ = run(args, rt, capsys)
    assert code == ExitCode.REFUSED and "prepared_key" in jsonl(out)[-1]["result"]["error"]

    approval.write_text(json.dumps({**request, "status": "approved"}))
    rt.verify_candidate = verify
    code, out, _ = run(args, rt, capsys)
    assert code == ExitCode.OK
    assert jsonl(out)[-1]["result"]["preparation"] == "operator_approved_preparation"


def test_fixture_local_preparation_needs_no_approval_but_never_pulls(tmp_path, capsys):
    async def missing_prepared(spec, purpose):
        return MISSING

    async def missing_base(spec, purpose):
        return {**MISSING, "original_present": False}

    async def verify(spec, patch, refresh):
        assert spec.environment.pull_policy.value == "never"
        return check(Verdict.ACCEPTED)

    patch = str(patch_file(tmp_path))
    rt = runtime(tmp_path, preparation_status=missing_prepared, verify_candidate=verify)
    code, out, _ = run(["verify", "--task", FIXTURE, "--patch", patch, "--json"], rt, capsys)
    assert code == 0
    assert jsonl(out)[-1]["result"]["preparation"] == "local_fixture_preparation"
    rt.preparation_status = missing_base
    code, out, _ = run(["verify", "--task", FIXTURE, "--patch", patch, "--json"], rt, capsys)
    assert code == ExitCode.REFUSED and "never pulls" in jsonl(out)[-1]["result"]["error"]


def test_docker_unavailable_is_infrastructure_failure(tmp_path, capsys):
    from perfpilot.execution.exceptions import DockerUnavailable

    async def status(spec, purpose):
        raise DockerUnavailable("Docker daemon is unavailable")

    rt = runtime(tmp_path, preparation_status=status)
    code, _, err = run(
        ["verify", "--task", FIXTURE, "--patch", str(patch_file(tmp_path))], rt, capsys
    )
    assert code == ExitCode.INFRASTRUCTURE and "DockerUnavailable" in err


# Outcomes and machine-readable output


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (Verdict.ACCEPTED, 0),
        (Verdict.NO_SIGNIFICANT_IMPROVEMENT, 3),
        (Verdict.CORRECTNESS_REGRESSION, 3),
        (Verdict.PATCH_REJECTED, 3),
        (Verdict.INCONCLUSIVE, 4),
        (Verdict.EXECUTION_ERROR, 6),
        (Verdict.BASELINE_INVALID, 6),
    ],
)
def test_verify_exit_codes_follow_host_verdict(tmp_path, capsys, verdict, expected):
    seen = []

    async def verify(spec, patch, refresh):
        seen.append((spec.environment.artifact_dir, refresh))
        return check(verdict)

    rt = runtime(tmp_path, verify_candidate=verify)
    argv = ["verify", "--task", FIXTURE, "--patch", str(patch_file(tmp_path)), "--json"]
    code, out, _ = run(argv, rt, capsys)
    lines = jsonl(out)
    assert code == expected
    assert seen == [(tmp_path / "cli" / FIXTURE, False)]
    assert all(line["schema"] == "perfpilot.cli.v1" for line in lines)
    result = lines[-1]
    assert result["type"] == "result" and result["exit_code"] == expected
    assert result["result"]["verdict"] == verdict.value
    assert result["result"]["authority"] == "host_verdict"
    assert result["result"]["host_repository_modified"] is False
    stages = [e["event"] for e in lines if e["type"] == "event"]
    assert [(s["event"], s["status"]) for s in stages] == [
        ("command_stage", "started"),
        ("command_stage", "completed"),
    ]
    assert stages[1]["verdict"] == verdict.value


@pytest.mark.parametrize(
    ("status", "expected"), [("succeeded", 0), ("partial", 4), ("failed", 6), ("timed_out", 6)]
)
def test_profile_exit_codes(tmp_path, capsys, status, expected):
    async def profile(spec):
        return SimpleNamespace(
            profile_id="p" * 32,
            status=SimpleNamespace(value=status),
            error=None,
            hotspots=[],
            summary_truncated=False,
            artifacts={},
        )

    code, out, _ = run(
        ["profile", "--task", FIXTURE, "--json"],
        runtime(tmp_path, profile_workload=profile),
        capsys,
    )
    assert code == expected
    assert jsonl(out)[-1]["result"]["authority"] == "host_diagnostic_profile"


def workflow_result(status, verdicts, final=None, error=None):
    return WorkflowResult(
        run_id="e" * 32,
        status=status,
        provider="scripted_fixture",
        model="scripted-fixture-responses",
        final_verdict=final,
        final_speedup=1.5 if final == "accepted" else None,
        error_type=error,
        attempts=[
            Attempt(patch_digest="d" * 64, hypothesis_id="h1", verdict=v, reason=v)
            for v in verdicts
        ],
        report_artifact="result.json",
    )


def optimize_runtime(tmp_path, result):
    async def build(spec, root):
        return SimpleNamespace(
            id="i" * 64,
            chunks=[1, 2],
            snapshot=SimpleNamespace(files=[1]),
            store=SimpleNamespace(close=lambda: None),
        )

    async def profile(spec):
        return SimpleNamespace(status=SimpleNamespace(value="succeeded"), hotspots=[], error=None)

    async def optimize(spec, index, model, profile):
        journal = ArtifactManager(spec.environment.artifact_dir, "f" * 32, [])
        await journal.event("stage_started", stage="verify")
        await journal.event(
            "verification", verdict="accepted", speedup=1.5, artifact="/host/secret/path"
        )
        await journal.event("run_completed", status=result.status)
        return result

    return runtime(
        tmp_path,
        build_index=build,
        profile_workload=profile,
        make_provider=lambda index, profile: object(),
        run_optimization=optimize,
    )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (workflow_result("accepted", ["accepted"], "accepted"), 0),
        (workflow_result("final_verification_failed", ["accepted"], "inconclusive"), 4),
        (workflow_result("duplicate_candidate", ["inconclusive", "invalid_patch"]), 4),
        (workflow_result("candidate_budget", ["no_significant_improvement"]), 3),
        (workflow_result("insufficient_evidence", []), 3),
        (workflow_result("invalid_baseline", []), 6),
        (workflow_result("TimeoutError", ["verification_error"], error="TimeoutError"), 6),
    ],
)
def test_optimize_streams_events_then_reports_host_outcome(tmp_path, capsys, result, expected):
    code, out, _ = run(
        ["optimize", "--task", FIXTURE, "--json"], optimize_runtime(tmp_path, result), capsys
    )
    lines = jsonl(out)
    assert code == expected
    assert lines[0]["type"] == "notice" and "SCRIPTED MODEL RESPONSES" in lines[0]["message"]
    events = [line for line in lines if line["type"] == "event"]
    kinds = [e["event"]["event"] for e in events]
    assert kinds == [
        "command_stage",
        "command_stage",
        "command_stage",
        "command_stage",
        "stage_started",
        "verification",
        "run_completed",
    ]
    verification = events[5]["event"]
    assert verification["speedup"] == 1.5 and "artifact" not in verification
    assert lines[-1]["type"] == "result" and lines[-1]["exit_code"] == expected
    payload = lines[-1]["result"]
    assert payload["model_responses"] == "scripted_fixture"
    assert payload["host_repository_modified"] is False


def test_plain_optimize_labels_scripted_and_host_sections(tmp_path, capsys):
    result = workflow_result("duplicate_candidate", ["inconclusive", "invalid_patch"])
    code, out, _ = run(
        ["optimize", "--task", FIXTURE, "--plain"], optimize_runtime(tmp_path, result), capsys
    )
    assert code == 4
    assert out.startswith("SCRIPTED MODEL RESPONSES — no live inference")
    assert "SCRIPTED FIXTURE FINDINGS" in out and "HOST VERDICT (authoritative)" in out
    assert "nothing was applied to the host repository" in out
    assert "/host/secret/path" not in out and "%" not in out.split("HOST VERDICT")[0].replace(
        "CV", ""
    )


def test_workflow_exit_never_rounds_inconclusive_up():
    assert workflow_exit("accepted", "inconclusive", ["accepted"], False) == 4
    assert workflow_exit("accepted", None, ["accepted"], False) == 3
    assert workflow_exit("cancelled", None, [], True) == 130


async def test_cancelled_optimize_propagates_and_closes_renderer(tmp_path):
    started = asyncio.Event()
    rt = optimize_runtime(tmp_path, workflow_result("accepted", [], "accepted"))

    async def blocked(spec, index, model, profile):
        started.set()
        await asyncio.sleep(60)

    rt.run_optimization = blocked
    reporter = Reporter("json", out=io.StringIO(), err=io.StringIO())
    task = asyncio.create_task(execute.optimize(FIXTURE, False, reporter, rt))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reporter._thread is None


def test_interrupt_maps_to_130(tmp_path, capsys, monkeypatch):
    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(app, "dispatch", interrupted)
    monkeypatch.setattr(app, "_leftovers", lambda *a: ("No PerfPilot containers remain.", []))
    code, out, _ = run(["optimize", "--task", FIXTURE, "--json"], runtime(tmp_path), capsys)
    assert code == ExitCode.INTERRUPTED
    assert "No PerfPilot containers remain" in jsonl(out)[-1]["result"]["error"]


# Rendering


def test_sanitize_keeps_only_bounded_whitelisted_fields():
    record = {
        "event": "lifecycle",
        "at": "2026-12-06T00:00:00+00:00",
        "status": "running",
        "container_id": "abc",
        "artifact": "/home/user/x",
    }
    assert sanitize(record) == {"event": "lifecycle", "at": record["at"], "status": "running"}
    long = sanitize({"event": "tool", "query": "q" * 1000, "result": {"x": list(range(50))}})
    assert len(long["query"]) == 240 and len(long["result"]["x"]) == 8
    assert sanitize({"event": "mystery", "secret": "v"}) == {"event": "mystery"}


def test_describe_never_invents_missing_baseline_fields():
    _, text = describe({"event": "baseline", "at": "x"}, "MODEL")
    assert "INVALID" not in text and "valid" not in text.replace("details", "")
    _, text = describe({"event": "baseline", "valid": False, "cache_hit": False}, "MODEL")
    assert "INVALID" in text


def test_model_events_use_the_supplied_authority_tag():
    tag, _ = describe({"event": "candidate", "hypothesis": "h"}, "SCRIPTED")
    assert tag == "SCRIPTED"
    tag, _ = describe({"event": "verification", "verdict": "accepted"}, "SCRIPTED")
    assert tag == "HOST"


def test_slow_renderer_drops_display_lines_without_blocking():
    reporter = Reporter("plain", out=io.StringIO(), queue_size=2)
    release = []

    def slow(*args):
        while not release:
            time.sleep(0.01)

    reporter._render = slow
    with reporter:
        started = time.monotonic()
        for n in range(50):
            reporter.observe("j", {"event": "tool", "n": n})
        assert time.monotonic() - started < 0.5
        release.append(True)
    # Every event is either rendered or counted; the count is exact, not a lower bound.
    assert reporter.dropped + reporter.rendered == 50
    assert reporter.dropped >= 40
    assert f"{reporter.dropped} display event(s) not shown" in reporter.out.getvalue()


def test_stalled_renderer_does_not_delay_exit_and_counts_unshown_events():
    out = io.StringIO()
    reporter = Reporter("plain", out=out, queue_size=8)
    blocked = []

    def stuck(*args):
        blocked.append(True)
        time.sleep(1.0)

    reporter._render = stuck
    reporter.__enter__()
    for n in range(5):
        reporter.observe("j", {"event": "tool", "n": n})
    while not blocked:
        time.sleep(0.01)
    started = time.monotonic()
    reporter.close(timeout=0.2)
    assert time.monotonic() - started < 0.5
    time.sleep(1.2)  # the in-flight render finishes; nothing further may be rendered
    assert reporter.rendered <= 1
    assert reporter.dropped == 4
    assert out.getvalue().count("not shown") == 1


def test_close_is_idempotent_and_reports_once():
    reporter = Reporter("plain", out=io.StringIO(), queue_size=1)
    reporter._render = lambda *args: time.sleep(0.05)
    with reporter:
        for n in range(10):
            reporter.observe("j", {"event": "tool", "n": n})
    reporter.close()
    reporter.close()
    assert reporter.out.getvalue().count("not shown") == 1
    assert reporter.dropped + reporter.rendered == 10


def test_rich_renderer_shows_indeterminate_activity(monkeypatch):
    from rich.console import Console

    monkeypatch.setenv("TERM", "xterm-256color")
    buffer = io.StringIO()
    reporter = Reporter("rich", out=buffer)
    reporter._console = Console(file=buffer, force_terminal=True, width=160)
    with reporter:
        reporter.observe("j", {"event": "stage_started", "stage": "baseline"})
        time.sleep(0.5)
        reporter.observe("j", {"event": "baseline", "valid": True, "tests_passed": 5})
        time.sleep(0.2)
    text = buffer.getvalue()
    assert "baseline running" in text and "progress not measurable" in text
    assert "5 tests passed" in text and "%" not in text.replace("CV", "")


def test_renderer_exception_is_isolated():
    out = io.StringIO()
    reporter = Reporter("plain", out=out)

    def broken(*args):
        raise RuntimeError("terminal failure")

    reporter._render = broken
    with reporter:
        reporter.observe("j", {"event": "tool"})
    assert reporter.rendered == 0


# Historical replay


def bundle_hashes():
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in BUNDLE.rglob("*") if p.is_file()}


@pytest.mark.parametrize("task", list(RUNS))
def test_replay_all_recorded_runs_without_changing_evidence(tmp_path, capsys, task):
    before = bundle_hashes()
    code, out, _ = run(["replay", "--task", task, "--instant", "--json"], runtime(tmp_path), capsys)
    lines = jsonl(out)
    record = json.loads((BUNDLE / "runs" / f"{RUNS[task]}.json").read_text())
    events = [line for line in lines if line["type"] == "recorded_event"]
    assert code == 0
    assert len(events) == len(record["events"])
    assert [e["recorded_at"] for e in events] == [e["at"] for e in record["events"]]
    assert [e["event"]["event"] for e in events] == [e["event"] for e in record["events"]]
    assert all(e["mode"] == "historical_replay" for e in events)
    assert events[0]["recorded_offset_seconds"] == 0
    assert "HISTORICAL REPLAY" in lines[0]["message"]
    assert lines[-1]["result"]["mode"] == "historical_replay"
    assert bundle_hashes() == before


def test_replay_pacing_uses_recorded_gaps(tmp_path, monkeypatch):
    from perfpilot.cli.replay import replay

    waits = []
    record = json.loads((BUNDLE / "runs" / f"{RUNS[SYMPY]}.json").read_text())
    reporter = Reporter("plain", out=io.StringIO())
    replay(
        reporter,
        bundle_path=BUNDLE,
        run_id=RUNS[SYMPY],
        task=None,
        speed=10,
        instant=False,
        max_gap=None,
        sleep=waits.append,
    )
    from datetime import datetime

    times = [datetime.fromisoformat(e["at"]) for e in record["events"]]
    expected = [(b - a).total_seconds() / 10 for a, b in zip(times, times[1:], strict=False)]
    assert waits == pytest.approx([w for w in expected if w])
    capped = []
    reporter = Reporter("plain", out=io.StringIO())
    replay(
        reporter,
        bundle_path=BUNDLE,
        run_id=RUNS[SYMPY],
        task=None,
        speed=1,
        instant=False,
        max_gap=2,
        sleep=capped.append,
    )
    assert max(capped) == 2
    assert "(gap compressed)" in reporter.out.getvalue()
    assert "rec +" in reporter.out.getvalue()


def test_replay_rejects_tampered_bundle_and_unknown_run(tmp_path, capsys):
    copy = tmp_path / "bundle"
    shutil.copytree(BUNDLE, copy)
    run_file = copy / "runs" / f"{RUNS[SYMPY]}.json"
    run_file.write_text(run_file.read_text().replace('"accepted"', '"rejected"', 1))
    code, _, _ = run(
        ["replay", "--task", SYMPY, "--instant", "--bundle", str(copy)], runtime(tmp_path), capsys
    )
    assert code == ExitCode.EVIDENCE_INVALID
    code, _, _ = run(
        ["replay", "--task", SYMPY, "--instant", "--bundle", str(tmp_path / "none")],
        runtime(tmp_path),
        capsys,
    )
    assert code == ExitCode.EVIDENCE_INVALID
    code, _, _ = run(["replay", "--run-id", "0" * 32, "--instant"], runtime(tmp_path), capsys)
    assert code == ExitCode.USAGE


def test_replay_imports_no_execution_or_provider_code():
    script = (
        "import sys\n"
        "from perfpilot.cli.app import main\n"
        "code = main(['replay', '--task', 'sympy__sympy-24884', '--instant', '--json'])\n"
        "heavy = [m for m in ('docker', 'openai', 'google.genai', 'sie_sdk', 'langgraph') "
        "if m in sys.modules]\n"
        "print(code, heavy, file=sys.stderr)\n"
        "assert code == 0 and not heavy\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_replay_ctrl_c_exits_130():
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "perfpilot.cli",
            "replay",
            "--task",
            SYMPY,
            "--speed",
            "0.1",
            "--plain",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # Background shells start children with SIGINT ignored; restore a terminal's default.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    assert process.stdout is not None
    deadline = time.monotonic() + 20
    while "rec +" not in process.stdout.readline():
        assert time.monotonic() < deadline
    process.send_signal(signal.SIGINT)
    _, err = process.communicate(timeout=20)
    assert process.returncode == ExitCode.INTERRUPTED
    assert "Interrupted" in err and "No execution was running" in err


# Utility commands


def test_runs_lists_historical_and_local_cli_runs(tmp_path, capsys):
    root = tmp_path / "cli"
    run_id = "e" * 32
    target = root / FIXTURE / run_id / run_id
    target.mkdir(parents=True)
    (target / "result.json").write_text(
        workflow_result("accepted", [], "accepted").model_dump_json()
    )
    other = root / FIXTURE / ("f" * 32) / ("f" * 32)
    other.mkdir(parents=True)
    (other / "result.json").write_text('{"verification_id": "x"}')
    code, out, _ = run(["runs", "--json"], runtime(tmp_path), capsys)
    rows = jsonl(out)[-1]["result"]["runs"]
    assert code == 0
    assert [r["source"] for r in rows] == ["historical_bundle"] * 3 + ["local_cli_run"]
    assert rows[-1]["run_id"] == run_id


def test_serve_binds_only_to_localhost(tmp_path, capsys, monkeypatch):
    import uvicorn

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app_, **kwargs: calls.append(kwargs))
    assert run(["serve", "--port", "8123"], runtime(tmp_path), capsys)[0] == 0
    assert calls == [{"host": "127.0.0.1", "port": 8123}]
    assert run(["serve", "--port", "80"], runtime(tmp_path), capsys)[0] == ExitCode.USAGE


def test_doctor_reports_presence_not_secret_values(tmp_path, capsys, monkeypatch):
    from perfpilot.cli import doctor

    async def no_docker(artifacts):
        return [doctor.check("Docker daemon", "fail", "unavailable: DockerException")]

    secret = "sk-test-" + "9" * 24
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.setattr(doctor, "docker_checks", no_docker)
    code, out, _ = run(["doctor", "--json"], runtime(tmp_path), capsys)
    checks = {c["check"]: c for c in jsonl(out)[-1]["result"]["checks"]}
    assert code == ExitCode.INFRASTRUCTURE
    assert secret not in out
    assert "openai: set" in checks["credentials (presence only)"]["detail"]
    assert checks["evidence bundle"]["status"] == "ok"


async def test_profile_probe_uses_the_same_bundle_as_profiling(tmp_path, monkeypatch):
    from perfpilot.cli.tasks import build_spec
    from perfpilot.profiling import engine

    bundles = []
    real = engine.environment

    class Stop(Exception):
        pass

    def capture(spec, config):
        bundles.append(real(spec, config)._bundle)
        raise Stop

    monkeypatch.setattr(engine, "environment", capture)
    spec = build_spec(FIXTURE, tmp_path)
    for call in (engine.preparation_status(spec), engine.profile_workload(spec)):
        with pytest.raises(Stop):
            await call
    assert bundles[0] == bundles[1]


def test_preparation_probe_matches_prepare_without_building(tmp_path):
    from docker.errors import NotFound

    from perfpilot.execution.docker import DockerExecutionEnvironment
    from perfpilot.schemas.execution import EnvironmentConfig

    image = SimpleNamespace(id="sha256:" + "a" * 64, attrs={"Config": {"WorkingDir": "/testbed"}})
    built = []

    class Images:
        prepared: set[str] = set()

        def get(self, name):
            if name == "base":
                return image
            if name in self.prepared:
                return SimpleNamespace(id="sha256:prepared")
            raise NotFound(name)

    client = SimpleNamespace(
        ping=lambda: True,
        images=Images(),
        api=SimpleNamespace(build=lambda **kwargs: built.append(kwargs) or []),
    )
    config = EnvironmentConfig(image="base", pull_policy="never", artifact_dir=tmp_path)
    env = DockerExecutionEnvironment(config, verification_bundle={"runner.py": "x"})
    probe = env._probe(client)
    assert probe["original_present"] and not probe["prepared_present"] and not built
    Images.prepared.add("perfpilot-prepared:" + probe["prepared_key"][:32])
    assert env._prepare(client) == "sha256:prepared" and not built
    assert (
        DockerExecutionEnvironment(config, verification_bundle={"runner.py": "y"})._probe(client)[
            "prepared_key"
        ]
        != probe["prepared_key"]
    )


# Path configuration (M13.1)


def test_paths_resolve_from_root_and_explicit_overrides(tmp_path, monkeypatch):
    from perfpilot.cli.settings import resolve_paths

    monkeypatch.chdir(tmp_path)
    default = resolve_paths()
    assert default.bundle == tmp_path / "demo/evidence"
    assert default.artifacts == tmp_path / "artifacts/cli"
    assert default.settings == tmp_path / ".env.local"
    repo = tmp_path / "repo"
    rooted = resolve_paths(repo, None, Path("out"))
    assert rooted.bundle == repo / "demo/evidence"
    assert rooted.ledger == repo / "artifacts/llm-ledger.sqlite"
    assert rooted.artifacts == tmp_path / "out"  # explicit relative paths follow the cwd


def test_root_option_finds_bundle_from_another_directory(tmp_path, capsys, monkeypatch):
    repo = Path.cwd()
    monkeypatch.chdir(tmp_path)
    argv = ["replay", "--task", SYMPY, "--instant", "--json"]
    assert app.main(argv) == ExitCode.EVIDENCE_INVALID
    capsys.readouterr()
    assert app.main([*argv, "--root", str(repo)]) == 0
    capsys.readouterr()
    assert app.main([*argv, "--bundle", str(repo / BUNDLE)]) == 0


def test_doctor_reports_resolved_paths_and_reads_only_root_settings(tmp_path, capsys, monkeypatch):
    from perfpilot.cli import doctor

    async def no_docker(artifacts):
        assert artifacts == tmp_path / "runs"
        return []

    for name in ("OPENAI_API_KEY", "GOOGLE_CLOUD_PROJECT", "SUPERLINKED_API_KEY", "SIE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env.local").write_text("OPENAI_API_KEY=present-value-123\n")
    (tmp_path / ".env.local").write_text("SIE_API_KEY=must-not-be-read\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(doctor, "docker_checks", no_docker)
    repo_bundle = Path(__file__).resolve().parents[2] / BUNDLE
    argv = [
        "doctor",
        "--json",
        "--root",
        str(root),
        "--bundle",
        str(repo_bundle),
        "--artifacts",
        "runs",
    ]
    code, out, _ = run(argv, None, capsys)
    result = jsonl(out)[-1]["result"]
    checks = {c["check"]: c for c in result["checks"]}
    assert code == 0
    assert result["paths"]["settings"] == str(root / ".env.local")
    assert result["paths"]["artifacts"] == str(tmp_path / "runs")
    assert checks["root"]["status"] == "info"
    assert "openai: set" in checks["credentials (presence only)"]["detail"]
    assert "superlinked: absent" in checks["credentials (presence only)"]["detail"]
    assert "present-value-123" not in out


def test_execution_and_runs_use_the_artifacts_option(tmp_path, capsys, monkeypatch):
    real = execute.Runtime
    built = []
    template = runtime(tmp_path)  # built before Runtime is replaced

    def factory(root):
        built.append(root)
        template.root, template.verify_candidate = root, verify
        return template

    async def verify(spec, patch, refresh):
        built.append(spec.environment.artifact_dir)
        return check(Verdict.ACCEPTED)

    monkeypatch.setattr(execute, "Runtime", factory)
    out_dir = tmp_path / "custom"
    argv = [
        "verify",
        "--task",
        FIXTURE,
        "--patch",
        str(patch_file(tmp_path)),
        "--artifacts",
        str(out_dir),
        "--json",
    ]
    assert app.main(argv) == 0
    assert built == [out_dir, out_dir / FIXTURE]
    monkeypatch.setattr(execute, "Runtime", real)
    capsys.readouterr()
    assert app.main(["runs", "--artifacts", str(out_dir), "--json"]) == 0
    assert jsonl(capsys.readouterr().out)[-1]["result"]["runs"][-1]["source"] == "historical_bundle"


def test_interrupt_report_only_counts_containers_this_run_owns(tmp_path, capsys, monkeypatch):
    import docker

    from perfpilot.cli.interrupts import Interrupted

    class Container:
        def __init__(self, name, owner):
            self.name, self.labels = name, {"io.perfpilot.environment": owner}

    class Client:
        containers = type(
            "C",
            (),
            {
                "list": lambda self, **kw: [
                    Container("perfpilot-mine", "a" * 32),
                    Container("perfpilot-other", "b" * 32),
                ]
            },
        )()

        def close(self):
            pass

    monkeypatch.setattr(docker, "from_env", lambda **kw: Client())
    reporter = Reporter("json", out=io.StringIO())
    reporter.observe("a" * 32, {"event": "lifecycle", "status": "running"})
    code = app.interrupted_report(
        reporter, "optimize", Interrupted(completed=True, interrupts=2, error=None)
    )
    result = json.loads(reporter.out.getvalue().splitlines()[-1])["result"]
    assert code == ExitCode.INTERRUPTED
    assert result["remaining_owned_containers"] == ["perfpilot-mine"]
    assert result["cleanup_completed"] is False
    assert "1 other PerfPilot container(s) exist and were not touched" in result["error"]


@pytest.mark.parametrize(
    ("text", "style"),
    [
        ("✓ Docker daemon: reachable", "green"),
        ("✗ evidence bundle: missing", "bold red"),
        ("! task sympy__sympy-26710: approval required", "yellow"),
        ("· credentials (presence only)", "dim"),
        ("verdict: accepted  (threshold 1.05×)", "green"),
        ("attempt 1: inconclusive · Coefficient of variation exceeds", "yellow"),
        ("candidate 1: patch_rejected", "red"),
        ("candidate: 5 passed / 0 failed · median 0.005 s", None),
        ("■ verification: inconclusive · 5 passed / 0 failed", "yellow"),
    ],
)
def test_outcome_colours_follow_reported_outcome(text, style):
    from perfpilot.cli.output import outcome_style

    assert outcome_style(text) == style


def test_colour_only_in_rich_mode(monkeypatch):
    from rich.console import Console

    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    rich_out = io.StringIO()
    reporter = Reporter("rich", out=rich_out)
    reporter._console = Console(file=rich_out, force_terminal=True, color_system="standard")
    reporter.section("HOST VERDICT", ["verdict: accepted", "attempt 1: inconclusive"])
    assert "\x1b[32m" in rich_out.getvalue() and "\x1b[33m" in rich_out.getvalue()
    for mode in ("plain", "json"):
        out = io.StringIO()
        Reporter(mode, out=out).section("HOST VERDICT", ["verdict: accepted"])
        Reporter(mode, out=out).note("x", style="bold red")
        assert "\x1b" not in out.getvalue()


def test_no_color_environment_disables_ansi_colour(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    from rich.console import Console

    out = io.StringIO()
    reporter = Reporter("rich", out=out)
    reporter._console = Console(file=out, force_terminal=True)
    reporter.section("HOST VERDICT", ["verdict: accepted"])
    assert "\x1b[32m" not in out.getvalue()
