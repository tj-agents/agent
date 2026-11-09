import io
import json
import shlex
import shutil
import subprocess
from pathlib import Path

import install
import pytest


def context_for(root: Path, *, windows: bool = False) -> install.Context:
    return install.Context(home=root, root=root, environ={}, windows=windows)


def test_partial_install_retries_only_unresolved_steps(tmp_path: Path) -> None:
    completed = tmp_path / "completed"
    repaired = tmp_path / "repaired"
    calls: list[str] = []

    def check_completed(context: install.Context) -> list[str]:
        return [] if completed.exists() else ["missing"]

    def apply_completed(context: install.Context) -> list[str]:
        calls.append("completed")
        completed.touch()
        return ["installed"]

    def check_repaired(context: install.Context) -> list[str]:
        return [] if repaired.exists() else ["missing"]

    def fail(context: install.Context) -> list[str]:
        raise RuntimeError("offline")

    def repair(context: install.Context) -> list[str]:
        calls.append("repair")
        repaired.touch()
        return ["installed"]

    first = install.Step("shell profiles", check_completed, apply_completed)
    second = install.Step("plugin setup", check_repaired, fail)
    context = context_for(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert install.run_steps([first, second], context, False, out, err) == 2
    command = shlex.split(err.getvalue().split("resume ", 1)[1])
    assert command[3:] == ["--step", "plugin setup"]
    assert "--onboard" not in command
    assert completed.exists()
    fixed = install.Step(second.name, check_repaired, repair)
    assert (
        install.run_steps([first, fixed], context, False, io.StringIO(), io.StringIO())
        == 0
    )
    assert calls == ["completed", "repair"]
    out, err = io.StringIO(), io.StringIO()
    assert install.run_steps([first, fixed], context, False, out, err) == 0
    assert calls == ["completed", "repair"]
    assert "resume " not in out.getvalue() + err.getvalue()


def test_cancellation_preserves_completed_state_and_stops_later_steps(
    tmp_path: Path,
) -> None:
    completed = tmp_path / "completed"

    def check(context: install.Context) -> list[str]:
        return ["missing"]

    def apply(context: install.Context) -> list[str]:
        completed.touch()
        return ["installed"]

    def cancel(context: install.Context) -> list[str]:
        raise KeyboardInterrupt

    def unexpected(context: install.Context) -> list[str]:
        pytest.fail("later steps must not run after cancellation")

    steps = [
        install.Step("shell profiles", check, apply),
        install.Step("harness permissions", check, cancel),
        install.Step("plugin setup", unexpected, unexpected),
    ]
    out, err = io.StringIO(), io.StringIO()
    assert install.run_steps(steps, context_for(tmp_path), False, out, err) == 130
    assert completed.exists()
    assert "cancelled harness permissions" in err.getvalue()
    arguments = shlex.split(err.getvalue().split("resume ", 1)[1])
    assert arguments[3:] == ["--step", "harness permissions", "--step", "plugin setup"]
    assert "--onboard" not in arguments


def test_required_failure_retains_unattempted_steps(tmp_path: Path) -> None:
    def fail(context: install.Context) -> list[str]:
        raise RuntimeError("download failed")

    def unexpected(context: install.Context) -> list[str]:
        pytest.fail("required failure must stop later steps")

    steps = [
        install.Step("native CLI", fail, unexpected, required=True),
        install.Step("shell profiles", unexpected, unexpected),
    ]
    out, err = io.StringIO(), io.StringIO()
    assert install.run_steps(steps, context_for(tmp_path), False, out, err) == 2
    arguments = shlex.split(err.getvalue().split("resume ", 1)[1])
    assert arguments[3:] == ["--step", "native CLI", "--step", "shell profiles"]


def test_check_reports_blocked_steps_without_applying_them(tmp_path: Path) -> None:
    def drift(context: install.Context) -> list[str]:
        return ["not installed"]

    def unexpected(context: install.Context) -> list[str]:
        pytest.fail("check must not apply steps or inspect unavailable prerequisites")

    steps = [
        install.Step("native CLI", drift, unexpected, required=True),
        install.Step("plugin setup", unexpected, unexpected),
    ]
    out, err = io.StringIO(), io.StringIO()
    assert install.run_steps(steps, context_for(tmp_path), True, out, err) == 1
    arguments = shlex.split(out.getvalue().split("resume ", 1)[1])
    assert arguments[3:] == ["--step", "native CLI", "--step", "plugin setup"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("windows", [False, True])
def test_resume_command_preserves_arguments_through_the_shell(
    tmp_path: Path, windows: bool
) -> None:
    shell = shutil.which("pwsh" if windows else "bash")
    if shell is None:
        pytest.skip(
            "PowerShell or Bash is required to verify the corresponding shell syntax"
        )
    root = tmp_path / "machine's setup ü $literal `literal`"
    script = root / ".agents/agent/runtime/install.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
    )
    command = install.resume_command(
        context_for(root, windows=windows), ["plugin setup", "shell profiles"]
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-Command", command]
        if windows
        else [shell, "-c", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    assert json.loads(result.stdout) == [
        "--step",
        "plugin setup",
        "--step",
        "shell profiles",
    ]
