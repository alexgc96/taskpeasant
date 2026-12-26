"""CLI output remains useful when the terminal encoding is not UTF-8."""

import os
import subprocess
import sys
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli(tmp_path, encoding, *args):
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    home.mkdir(exist_ok=True)
    xdg.mkdir(exist_ok=True)
    taskrc = tmp_path / "taskrc"
    taskrc.write_text("", encoding="utf-8")
    config = tmp_path / "config.yaml"
    config.write_text("{}\n", encoding="utf-8")
    data = tmp_path / "tasks.yaml"
    if not data.exists():
        data.write_text("taskpeasant_tasks: []\n", encoding="utf-8")

    env = os.environ.copy()
    env.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "TASKPEASANT_FILE": str(data),
        "TASKPEASANT_CONFIG": str(config),
        "TASKPEASANT_TASKRC": str(taskrc),
        "TASKRC": str(taskrc),
        "PYTHONIOENCODING": encoding,
    })
    env.pop("PYTHONUTF8", None)

    result = subprocess.run(
        [sys.executable, "-m", "taskpeasant", "-f", str(data), *args],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return result, data


def _output(result, encoding):
    return result.stdout.decode(encoding), result.stderr.decode(encoding)


def test_cp1252_cli_saves_task_and_displays_success_and_error(tmp_path):
    added, data = _run_cli(tmp_path, "cp1252", "add", "one")

    stdout, stderr = _output(added, "cp1252")
    assert added.returncode == 0
    assert "OK Created task" in stdout
    assert stderr == ""
    state = yaml.safe_load(data.read_text(encoding="utf-8"))
    assert [task["description"] for task in state["taskpeasant_tasks"]] == ["one"]

    missing, _ = _run_cli(tmp_path, "cp1252", "99", "done")
    stdout, stderr = _output(missing, "cp1252")
    assert missing.returncode == 0
    assert "ERROR No task with ID 99" in stdout
    assert stderr == ""
    state = yaml.safe_load(data.read_text(encoding="utf-8"))
    assert len(state["taskpeasant_tasks"]) == 1


def test_utf8_cli_keeps_unicode_status_glyphs(tmp_path):
    added, _ = _run_cli(tmp_path, "utf-8", "add", "one")
    stdout, stderr = _output(added, "utf-8")
    assert added.returncode == 0
    assert "✓ Created task" in stdout
    assert stderr == ""

    missing, _ = _run_cli(tmp_path, "utf-8", "99", "done")
    stdout, stderr = _output(missing, "utf-8")
    assert missing.returncode == 0
    assert "✗ No task with ID 99" in stdout
    assert stderr == ""
