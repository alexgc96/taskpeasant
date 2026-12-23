"""tp's own options go to argparse; every other token is the command (#32)."""

from __future__ import annotations

import pytest

from taskpeasant import read_tasks
from taskpeasant.__main__ import main


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run `tp` in an empty cwd and $HOME, with no ambient config."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("XDG_CONFIG_HOME", "TASKPEASANT_CONFIG", "TASKPEASANT_FILE"):
        monkeypatch.delenv(var, raising=False)

    def _run(*argv):
        monkeypatch.setattr("sys.argv", ["tp", *argv])
        main()

    return _run


def test_modify_removes_dash_tag(run):
    run("-f", "t.yaml", "add", "buy milk", "+someday")
    run("-f", "t.yaml", "1", "modify", "+urgent", "-someday", "project:studio")
    task = read_tasks("t.yaml")[0]
    assert task.tags == ["urgent"]
    assert task.project == "studio"


def test_dash_tag_filters_list(run, capsys):
    run("-f", "t.yaml", "add", "tagged", "+urgent")
    run("-f", "t.yaml", "add", "plain")
    capsys.readouterr()
    run("-f", "t.yaml", "-urgent", "list")
    out = capsys.readouterr().out
    assert "plain" in out
    assert "tagged" not in out


@pytest.mark.parametrize("tag", ["-family", "-home", "-yoga"])
def test_dash_tag_is_not_read_as_tp_option(run, tmp_path, tag):
    """-f, -h and -y must not be picked out of the front of a tag."""
    run("-f", "t.yaml", "add", "call mom", tag)
    assert [t.description for t in read_tasks("t.yaml")] == [f"call mom {tag}"]
    assert not list(tmp_path.glob("amily*"))


@pytest.mark.parametrize("flag", [["--file", "t.yaml"], ["-f", "t.yaml"],
                                  ["--file=t.yaml"]])
def test_file_option_forms(run, flag):
    run(*flag, "add", "a task")
    assert len(read_tasks("t.yaml")) == 1


def test_double_dash_is_still_accepted(run):
    run("-f", "t.yaml", "add", "buy milk", "+someday")
    run("-f", "t.yaml", "--", "1", "modify", "-someday")
    assert read_tasks("t.yaml")[0].tags == []


@pytest.mark.parametrize("argv", [["--verbose", "list"], ["--file"],
                                  ["--fil", "t.yaml", "list"],
                                  ["-fwork.yaml", "+work", "delete"],
                                  ["-yfwork.yml", "list"]])
def test_bad_leading_option_exits_2(run, argv):
    with pytest.raises(SystemExit) as exc:
        run(*argv)
    assert exc.value.code == 2


@pytest.mark.parametrize("words", [["--force", "bug"], ["--force bug"],
                                   ["press", "-y"], ["see", "-f", "main.c"]])
def test_words_after_the_command_are_not_tp_options(run, tmp_path, words):
    run("-f", "t.yaml", "add", "fix")
    run("-f", "t.yaml", "1", "annotate", *words)
    note = read_tasks("t.yaml")[0].annotations[0]
    assert note["description"] == " ".join(words)
    assert not (tmp_path / "main.c").exists()


def test_rc_override_may_precede_tp_options(run):
    run("rc.verbose=nothing", "--file", "t.yaml", "add", "a task")
    assert len(read_tasks("t.yaml")) == 1


def test_double_dash_after_the_command_is_dropped(run):
    run("-f", "t.yaml", "add", "one")
    run("-f", "t.yaml", "1", "annotate", "--", "hello")
    assert read_tasks("t.yaml")[0].annotations[0]["description"] == "hello"
    run("-f", "t.yaml", "1", "--", "done")
    assert read_tasks("t.yaml")[0].status == "completed"
