"""Words after `--` are literal text, and add/log keep `-word` (#33).

Every case runs through both execute_command and the `tp` entry point.
"""

from __future__ import annotations

import shlex

import pytest

from taskpeasant import execute_command, read_tasks
from taskpeasant.__main__ import main


@pytest.fixture(params=["library", "cli"])
def run(request, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("XDG_CONFIG_HOME", "TASKPEASANT_CONFIG", "TASKPEASANT_FILE",
                "TASKPEASANT_TASKRC", "TASKRC"):
        monkeypatch.delenv(var, raising=False)

    def _run(line):
        if request.param == "library":
            execute_command("task " + line, "t.yaml")
        else:
            monkeypatch.setattr(
                "sys.argv", ["tp", "-f", "t.yaml", *shlex.split(line)])
            main()

    return _run


def tasks():
    return read_tasks("t.yaml")


def notes(task):
    return [a["description"] for a in task.annotations]


@pytest.mark.parametrize("line, description", [
    ("add -- project:Home needs -scheduling",
     "project:Home needs -scheduling"),
    ("add buy -- +milk due:tomorrow", "buy +milk due:tomorrow"),
    ("add -- rc.x=1 due:garbage", "rc.x=1 due:garbage"),
    ("add -- see you next week", "see you next week"),
    ("add -- a -- b", "a -- b"),
    ("add -- please count done", "please count done"),
    ("log -- did -this +z next", "did -this +z next"),
    ("add call mom -family", "call mom -family"),
    ("log fixed -it", "fixed -it"),
    ("-- add two", "two"),
])
def test_new_task_description(run, line, description):
    run(line)
    [task] = tasks()
    assert task.description == description
    assert not task.tags and not task.project and not task.due


def test_add_keeps_dash_word_and_still_reads_tags(run):
    run("add call -family +y")
    [task] = tasks()
    assert (task.description, task.tags) == ("call -family", ["y"])


@pytest.mark.parametrize("line, expected", [
    ("1 annotate -- -a +b project:c", "-a +b project:c"),
    ("1 annotate -- next", "next"),
    ("+seed annotate -- next week", "next week"),
])
def test_annotate_is_literal(run, line, expected):
    run("add one +seed")
    run(line)
    assert notes(tasks()[0]) == [expected]


@pytest.mark.parametrize("line, expected", [
    ("1 append -- -x +y", "one -x +y"),
    ("1 prepend -- -x", "-x one"),
    ("+seed append -- project:c", "one project:c"),
    ("1 modify -- -family +q project:d", "-family +q project:d"),
    ("+seed modify -- -seed", "-seed"),
])
def test_text_verbs_are_literal(run, line, expected):
    run("add one +seed")
    run(line)
    [task] = tasks()
    assert (task.description, task.tags, task.project) == (
        expected, ["seed"], "")


def test_modify_still_removes_a_tag(run):
    run("add one +family")
    run("1 modify -family")
    assert tasks()[0].tags == []


@pytest.mark.parametrize("line", ["1 -- done", "+seed -- done"])
def test_double_dash_before_a_verb_is_dropped(run, line):
    run("add one +seed")
    run(line)
    assert tasks()[0].status == "completed"


def test_leading_double_dash_keeps_the_grammar(run):
    run("add one +someday")
    run("-- 1 modify -someday")
    assert tasks()[0].tags == []


@pytest.mark.parametrize("line", ["+seed -- done rc.bulk=0",
                                  "-- rc.bulk=0 1 done"])
def test_rc_override_after_a_dropped_double_dash(run, line):
    run("add one +seed")
    run(line)
    assert tasks()[0].status == "completed"


def test_rc_override_is_not_stored_when_double_dash_is_dropped(run):
    run("add one")
    run("1 -- modify rc.bulk=0 newtext")
    assert tasks()[0].description == "newtext"


@pytest.mark.parametrize("line, expected", [
    ("1 MODIFY -- -seed", "-seed"),
    ("1 Append -- foo -- bar", "one foo -- bar"),
])
def test_uppercase_text_verbs_are_literal_too(run, line, expected):
    run("add one +seed")
    run(line)
    [task] = tasks()
    assert (task.description, task.tags) == (expected, ["seed"])


def test_alias_for_a_text_verb_keeps_the_literal_words(tmp_path):
    from taskpeasant._taskrc import Taskrc
    path = str(tmp_path / "a.yaml")
    execute_command("a -- +x rc.y=1", path, Taskrc({"alias.a": "add"}))
    assert read_tasks(path)[0].description == "+x rc.y=1"
