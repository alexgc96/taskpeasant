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


def test_cp1252_cli_escapes_unencodable_task_data(tmp_path):
    added, data = _run_cli(
        tmp_path, "utf-8", "add", "café 🚀", "project:café 🚀", "+café🚀")
    assert added.returncode == 0

    commands = [
        (("list",), "café \\U0001f680"),
        (("next",), "café \\U0001f680"),
        (("all",), "café \\U0001f680"),
        (("1", "info"), "café \\U0001f680"),
        (("projects",), "café \\U0001f680"),
        (("tags",), "café\\U0001f680"),
        (("summary",), "café \\U0001f680"),
        (("_get", "1.description"), "café \\U0001f680"),
    ]
    for args, expected in commands:
        result, _ = _run_cli(tmp_path, "cp1252", *args)
        stdout, stderr = _output(result, "cp1252")
        assert result.returncode == 0, (args, stderr)
        assert expected in stdout, (args, stdout)
        assert stderr == "", args

    state = yaml.safe_load(data.read_text(encoding="utf-8"))
    assert state["taskpeasant_tasks"][0]["description"] == "café 🚀"


def test_explicit_pythonioencoding_error_handler_is_preserved(tmp_path):
    added, _ = _run_cli(tmp_path, "utf-8", "add", "café 🚀")
    assert added.returncode == 0

    result, _ = _run_cli(
        tmp_path, "cp1252:replace", "_get", "1.description")
    stdout, stderr = _output(result, "cp1252")

    assert result.returncode == 0, stderr
    assert stdout.strip() == "café ?"
    assert stderr == ""


def test_main_accepts_stdout_without_reconfigure(monkeypatch):
    from taskpeasant import __main__ as cli

    called = []
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.setattr(cli.sys, "stdout", object())
    monkeypatch.setattr(cli, "_main", lambda: called.append(True))

    cli.main()

    assert called == [True]
