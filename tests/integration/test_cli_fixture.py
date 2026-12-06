"""Real Docker CLI runs on the approved local fixture. Scripted model responses only."""

import io
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import docker
import pytest
from docker.errors import DockerException

from perfpilot.cli import app, execute
from perfpilot.cli.codes import ExitCode

pytestmark = pytest.mark.integration
FIXTURE = "algorithmic-fixture-v2"
SOURCE = Path("tests/fixtures/profiling/repo/src/algorithmic.py")


def require_fixture():
    try:
        with closing(docker.from_env(timeout=10)) as client:
            client.ping()
            client.images.get("perfpilot-fixture:m5")
    except (DockerException, OSError) as error:
        pytest.skip(f"Docker/fixture image unavailable: {type(error).__name__}")


def labelled_containers():
    with closing(docker.from_env(timeout=10)) as client:
        return client.containers.list(all=True, filters={"label": "io.perfpilot.environment"})


def jsonl(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def scripted_patch(tmp_path):
    import difflib

    old = SOURCE.read_text()
    new = old.replace(
        "    seen = []\n",
        "    items = list(items)\n"
        "    if all(type(item) is int for item in items):\n"
        "        return list(dict.fromkeys(items))\n"
        "    seen = []\n",
    )
    path = "src/algorithmic.py"
    patch = tmp_path / "fixture.diff"
    patch.write_text(
        f"diff --git a/{path} b/{path}\n"
        + "".join(
            difflib.unified_diff(
                old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"
            )
        )
    )
    return patch


def test_cli_offline_fixture_optimize_and_verify(tmp_path, capsys):
    require_fixture()
    before = SOURCE.read_bytes()
    runtime = execute.Runtime(root=tmp_path / "cli")
    code = app.main(["optimize", "--task", FIXTURE, "--json"], runtime=runtime)
    lines = jsonl(capsys.readouterr().out)
    result = lines[-1]
    assert result["type"] == "result" and result["exit_code"] == code
    assert code in {ExitCode.OK, ExitCode.NOT_ACCEPTED, ExitCode.INCONCLUSIVE}
    payload = result["result"]
    assert payload["model_responses"] == "scripted_fixture"
    assert payload["provider"] == "scripted_fixture"
    kinds = [line["event"]["event"] for line in lines if line["type"] == "event"]
    for kind in ("command_stage", "lifecycle", "measurement_started", "baseline", "tool"):
        assert kind in kinds
    assert kinds[-1] == "run_completed"
    report = json.loads(Path(payload["report"]).read_text())
    assert report["status"] == payload["status"]
    assert all("container_id" not in line.get("event", {}) for line in lines)

    code = app.main(
        ["verify", "--task", FIXTURE, "--patch", str(scripted_patch(tmp_path)), "--json"],
        runtime=runtime,
    )
    verified = jsonl(capsys.readouterr().out)[-1]
    assert verified["exit_code"] == code
    assert verified["result"]["candidate"]["tests_passed"] == 5
    assert verified["result"]["baseline"]["cache_hit"] is True
    assert SOURCE.read_bytes() == before
    assert not labelled_containers()


def owned_environment_ids(root):
    return {p.parent.name for p in root.rglob("events.jsonl") if "lifecycle" in p.read_text()}


def remove_owned(root):
    """Teardown safety net: remove only containers created under this test's artifact root."""
    owned = owned_environment_ids(root)
    with closing(docker.from_env(timeout=10)) as client:
        for container in client.containers.list(
            all=True, filters={"label": "io.perfpilot.environment"}
        ):
            if container.labels.get("io.perfpilot.environment") in owned:
                container.remove(force=True, v=True)


def test_cli_repeated_ctrl_c_still_completes_owned_cleanup(tmp_path):
    require_fixture()
    root = tmp_path / "cli"
    script = (
        "import sys\nfrom pathlib import Path\n"
        "from perfpilot.cli import app, execute\n"
        f"sys.exit(app.main(['optimize', '--task', '{FIXTURE}', '--json'], "
        f"runtime=execute.Runtime(root=Path({str(root)!r}))))\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    try:
        assert process.stdout is not None
        deadline = time.monotonic() + 240
        while True:
            line = process.stdout.readline()
            assert line and time.monotonic() < deadline, "run ended before a measurement"
            record = json.loads(line)
            event = record.get("event") or {}
            if record.get("type") == "event" and event.get("event") == "measurement_started":
                break
        time.sleep(1.0)  # a measurement container is now being created or running
        # Cleanup of one container takes ~0.1 s; repeats 10 ms apart land inside it.
        for _ in range(5):
            process.send_signal(signal.SIGINT)
            time.sleep(0.01)
        out, err = process.communicate(timeout=180)
        assert process.returncode == ExitCode.INTERRUPTED, err
        result = jsonl(out)[-1]["result"]
        assert result["cleanup_completed"] is True, result
        assert result["remaining_owned_containers"] == []
        assert "repeated interrupt ignored" in err
        records = [
            json.loads(p.read_text())
            for p in root.rglob("result.json")
            if p.parent.name == p.parent.parent.name and '"run_id"' in p.read_text()
        ]
        assert [r["status"] for r in records] == ["cancelled"]
        owned = owned_environment_ids(root)
        assert owned
        assert not [
            c for c in labelled_containers() if c.labels.get("io.perfpilot.environment") in owned
        ]
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        remove_owned(root)


def test_cli_ctrl_c_cancels_and_cleans_up(tmp_path):
    require_fixture()
    script = (
        "import sys\nfrom pathlib import Path\n"
        "from perfpilot.cli import app, execute\n"
        f"sys.exit(app.main(['optimize', '--task', '{FIXTURE}', '--plain'], "
        f"runtime=execute.Runtime(root=Path({str(tmp_path / 'cli')!r}))))\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        # Background shells start children with SIGINT ignored; restore a terminal's default.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    assert process.stdout is not None
    deadline = time.monotonic() + 240
    while "performance run started" not in process.stdout.readline():
        assert time.monotonic() < deadline and process.poll() is None
    process.send_signal(signal.SIGINT)
    _, err = process.communicate(timeout=120)
    assert process.returncode == ExitCode.INTERRUPTED, err
    assert "Cancellation and cleanup completed" in err
    assert "No containers owned by this run remain" in err
    results = [
        json.loads(p.read_text())
        for p in (tmp_path / "cli").rglob("result.json")
        if p.parent.name == p.parent.parent.name and '"run_id"' in p.read_text()
    ]
    assert [r["status"] for r in results] == ["cancelled"]
    assert results[0]["selected_patch"] is None
    assert not labelled_containers()


class ScriptedPrompter:
    def __init__(self, answers):
        self.answers = list(answers)
        self.pauses = 0

    def select(self, message, options):
        value = self.answers.pop(0)
        assert value in {o.value for o in options if not o.disabled}, (message, value)
        return value

    def text(self, message, default=""):
        return self.answers.pop(0)

    def confirm(self, message, default=True):
        return self.answers.pop(0)

    def pause(self):
        self.pauses += 1


def test_interactive_menu_complete_fixture_workflow(tmp_path, capsys):
    """Settings → scripted fixture optimize → verify its patch → runs → doctor, via the menu."""
    require_fixture()
    from rich.console import Console

    from perfpilot.cli import menu

    root = tmp_path / "cli"
    patch = scripted_patch(tmp_path)
    prompter = ScriptedPrompter(
        [
            "settings",
            "artifacts",
            str(root),
            menu.BACK,
            "optimize",
            "scripted",
            FIXTURE,
            True,
            "verify",
            FIXTURE,
            str(patch),
            False,
            True,
            "runs",
            "doctor",
            "quit",
        ]
    )
    screen = menu.Screen(Console(file=io.StringIO(), width=200))
    assert menu.run_menu(prompter, runner=menu.default_runner, screen=screen) == 0
    assert not prompter.answers and prompter.pauses == 4
    notes = screen.console.file.getvalue()
    codes = [int(n) for n in re.findall(r"Finished: exit (\d+)", notes)]
    assert codes[0] in {ExitCode.OK, ExitCode.NOT_ACCEPTED, ExitCode.INCONCLUSIVE}
    assert codes[1] in {ExitCode.OK, ExitCode.NOT_ACCEPTED, ExitCode.INCONCLUSIVE}
    assert codes[2:] == [0, 0]
    out = capsys.readouterr().out
    assert "SCRIPTED MODEL RESPONSES" in out and "HOST VERDICT" in out
    assert "local_cli_run" in out and "leftover containers: 0" in out
    workflow = [
        p
        for p in root.rglob("result.json")
        if p.parent.name == p.parent.parent.name and '"run_id"' in p.read_text()
    ]
    assert len(workflow) == 1
    assert SOURCE.exists() and not labelled_containers()
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
