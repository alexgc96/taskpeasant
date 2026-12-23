"""Storage guarantees: atomic writes and the cross-process write lock.

These cover the two hardening features that shipped in 0.5.0 without tests
of their own. A regression here would otherwise leave the suite green, so
the tests target `write_tasks` and `_os_exclusive_lock` directly.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time as time_mod

import pytest
import yaml

from taskpeasant import execute_command, read_tasks, storage
from taskpeasant.storage import _os_exclusive_lock, _win_exclusive, write_tasks


def _original_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def _tmp_files(directory):
    return sorted(p.name for p in os.scandir(directory) if p.name.endswith(".tmp"))


def _write_seed(path, content):
    with open(path, "w", encoding="utf-8") as fh:
        yaml.dump(content, fh, default_flow_style=False, sort_keys=False)


# 1. A failed write leaves the original intact and removes its temp file.
def test_failed_replace_leaves_original_intact(monkeypatch, tmp_path, yaml_file, make_task):
    seed = {"studio_meta": {"name": "keep me"}, "taskpeasant_tasks": []}
    _write_seed(yaml_file, seed)
    before = _original_bytes(yaml_file)

    def boom(src, dst):
        # Let the temp file be created, then fail the rename so the cleanup
        # path in write_tasks runs.
        raise OSError("simulated rename failure")

    monkeypatch.setattr(storage.os, "replace", boom)
    with pytest.raises(OSError, match="simulated rename failure"):
        write_tasks(yaml_file, [make_task(description="never lands")])

    assert _original_bytes(yaml_file) == before
    # The lock sidecar is expected; only stray .tmp files are a problem.
    assert _tmp_files(tmp_path) == []


def test_failed_dump_leaves_original_intact(monkeypatch, tmp_path, yaml_file, make_task):
    seed = {"tasks": {"context": "work"}, "taskpeasant_tasks": []}
    _write_seed(yaml_file, seed)
    before = _original_bytes(yaml_file)

    def boom(*args, **kwargs):
        raise OSError("simulated dump failure")

    monkeypatch.setattr(storage.yaml, "dump", boom)
    with pytest.raises(OSError, match="simulated dump failure"):
        write_tasks(yaml_file, [make_task()])

    assert _original_bytes(yaml_file) == before
    assert _tmp_files(tmp_path) == []


# 2. No temp files left after a normal write, and write_tasks takes the OS lock.
def test_normal_write_leaves_no_temp_files(tmp_path, yaml_file, make_task):
    write_tasks(yaml_file, [make_task(description="one")])
    assert _tmp_files(tmp_path) == []
    with open(yaml_file, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    assert [t["description"] for t in doc["taskpeasant_tasks"]] == ["one"]


def test_write_tasks_acquires_os_exclusive_lock(monkeypatch, yaml_file, make_task):
    observed = []
    real_replace = storage.os.replace

    def spy_replace(src, dst):
        depth_map = getattr(storage._os_lock_depth, "by_path", {})
        observed.append((depth_map.get(yaml_file, 0), os.path.exists(yaml_file + ".lock")))
        return real_replace(src, dst)

    monkeypatch.setattr(storage.os, "replace", spy_replace)
    write_tasks(yaml_file, [make_task(description="locked")])
    assert observed == [(1, True)]
    assert storage._os_lock_depth.by_path.get(yaml_file, 0) == 0


# 3. Sibling keys survive an atomic write.
def test_sibling_keys_survive_atomic_write(yaml_file, make_task):
    seed = {
        "studio_meta": {"name": "host app", "version": 3},
        "tasks": {"context": "work", "labels": ["a", "b"]},
        "taskpeasant_tasks": [],
    }
    _write_seed(yaml_file, seed)
    write_tasks(yaml_file, [make_task(description="atomic")])
    with open(yaml_file, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    assert doc["studio_meta"] == seed["studio_meta"]
    assert doc["tasks"] == seed["tasks"]
    assert len(doc["taskpeasant_tasks"]) == 1


# 4. The lock is re-entrant in one thread without re-acquiring the backend lock.
def test_lock_is_reentrant_in_one_thread(monkeypatch, yaml_file, make_task):
    acquisitions = 0
    real_win_exclusive = storage._win_exclusive

    class _FastClock:
        def __init__(self):
            self.t = 0.0

        def monotonic(self):
            return self.t

        def sleep(self, _secs):
            self.t += 31.0

    clock = _FastClock()
    monkeypatch.setattr(storage.sys, "platform", "win32")
    monkeypatch.setattr(time_mod, "monotonic", clock.monotonic)
    monkeypatch.setattr(time_mod, "sleep", clock.sleep)

    @storage.contextlib.contextmanager
    def counting_win_exclusive(lock_path):
        nonlocal acquisitions
        acquisitions += 1
        with real_win_exclusive(lock_path):
            yield

    monkeypatch.setattr(storage, "_win_exclusive", counting_win_exclusive)

    # Without re-entry tracking, _win_exclusive would fail immediately on TimeoutError
    # rather than hanging; with re-entry, the backend lock is entered only once.
    with _os_exclusive_lock(yaml_file):
        assert os.path.exists(yaml_file + ".lock")
        write_tasks(yaml_file, [make_task(description="reentrant")])
        assert acquisitions == 1
    assert not os.path.exists(yaml_file + ".lock")


def test_reentrant_lock_depth_is_restored(yaml_file, monkeypatch):
    class _FastClock:
        def __init__(self):
            self.t = 0.0

        def monotonic(self):
            return self.t

        def sleep(self, _secs):
            self.t += 31.0

    clock = _FastClock()
    monkeypatch.setattr(storage.sys, "platform", "win32")
    monkeypatch.setattr(time_mod, "monotonic", clock.monotonic)
    monkeypatch.setattr(time_mod, "sleep", clock.sleep)

    with _os_exclusive_lock(yaml_file):
        depth = storage._os_lock_depth.by_path
        before = {k: v for k, v in depth.items() if k != yaml_file}
        assert depth[yaml_file] == 1
        with _os_exclusive_lock(yaml_file):
            assert depth[yaml_file] == 2
        assert depth[yaml_file] == 1
    assert depth[yaml_file] == 0
    for key, value in before.items():
        assert depth.get(key) == value


# 5. Windows path: a pre-existing sidecar triggers TimeoutError once the
# deadline is reached, without waiting the full 30 seconds.
def test_win_exclusive_times_out_when_sidecar_exists(monkeypatch, tmp_path):
    lock_path = str(tmp_path / "tasks.yaml.lock")
    with open(lock_path, "w") as fh:
        fh.write("")

    class _Clock:
        def __init__(self):
            self.t = 0.0

        def monotonic(self):
            return self.t

        def sleep(self, _secs):
            self.t += 31.0  # jump past the 30 s deadline on the first wait

    clock = _Clock()
    monkeypatch.setattr(time_mod, "monotonic", clock.monotonic)
    monkeypatch.setattr(time_mod, "sleep", clock.sleep)

    with pytest.raises(TimeoutError, match="Could not acquire write lock"):
        with _win_exclusive(lock_path):
            pass


# 6. The lock excludes another process (POSIX). A child holds the advisory
# lock, then a second child signals startup before attempting the lock and
# must wait until the holder releases it.
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fcntl.flock only")
def test_lock_excludes_another_process(tmp_path, yaml_file):
    lock_path = yaml_file + ".lock"
    ready = str(tmp_path / "ready")
    started = str(tmp_path / "started")
    release = str(tmp_path / "release")
    acquired = str(tmp_path / "acquired")
    repo_root = os.path.dirname(os.path.dirname(storage.__file__))

    holder = textwrap.dedent(
        """
        import os, sys, time
        sys.path.insert(0, {repo!r})
        from taskpeasant.storage import _posix_exclusive
        with _posix_exclusive({lock!r}):
            open({ready!r}, "w").close()
            deadline = time.monotonic() + 10
            while not os.path.exists({release!r}) and time.monotonic() < deadline:
                time.sleep(0.02)
        """.format(repo=repo_root, lock=lock_path, ready=ready, release=release)
    )

    contender = textwrap.dedent(
        """
        import sys
        sys.path.insert(0, {repo!r})
        from taskpeasant.storage import _posix_exclusive
        open({started!r}, "w").close()
        with _posix_exclusive({lock!r}):
            open({acquired!r}, "w").close()
        """.format(repo=repo_root, lock=lock_path, started=started, acquired=acquired)
    )

    holder_proc = subprocess.Popen([sys.executable, "-c", holder])
    try:
        deadline = time_mod.monotonic() + 10.0
        while not os.path.exists(ready) and time_mod.monotonic() < deadline:
            time_mod.sleep(0.02)
        assert os.path.exists(ready), "holder never acquired the lock"

        contender_proc = subprocess.Popen([sys.executable, "-c", contender])
        try:
            deadline = time_mod.monotonic() + 10.0
            while not os.path.exists(started) and time_mod.monotonic() < deadline:
                time_mod.sleep(0.02)
            assert os.path.exists(started), "contender never started"

            time_mod.sleep(0.15)
            assert contender_proc.poll() is None, "contender acquired a held lock"
            assert not os.path.exists(acquired)

            open(release, "w").close()
            contender_proc.wait(timeout=10)
            assert contender_proc.returncode == 0
            assert os.path.exists(acquired)
        finally:
            if contender_proc.poll() is None:
                open(release, "w").close()
                contender_proc.wait(timeout=10)
    finally:
        open(release, "w").close()
        holder_proc.wait(timeout=10)


@pytest.mark.parametrize("content", [
    "int main(void) {\n\treturn 0;\n}\n",  # not YAML
    "just a line of text\n",               # YAML, but not a mapping
])
def test_write_refuses_to_overwrite_a_foreign_file(tmp_path, content):
    path = tmp_path / "main.c"
    path.write_text(content)
    with pytest.raises(ValueError):
        write_tasks(str(path), [])
    assert path.read_text() == content


# ─────────────────────────────────────────────────────────────────────────────
# A failed read must never lead to a write (#34).

_GOOD = "- {uuid: a1111111-1111-1111-1111-111111111111, description: one}\n"

_DAMAGED = {
    "bad-field": "taskpeasant_tasks:\n" + _GOOD
                 + "- {uuid: b2222222, description: two, annotations: 5}\n",
    "bare-string": "taskpeasant_tasks:\n" + _GOOD + "- buy milk\n",
    "not-a-list": "taskpeasant_tasks:\n  a: {description: keepme}\n",
    "legacy-list": "tasks:\n" + _GOOD + "- buy milk\n",
    "legacy-beside-new": "taskpeasant_tasks:\n" + _GOOD + "tasks:\n- buy milk\n",
}

_WRITES = ["add new", "log new", "a1111111 done", "a1111111 annotate hi",
           "+x done", 'import {"description": "new"}', "undo"]


@pytest.mark.parametrize("command", _WRITES)
@pytest.mark.parametrize("damage", _DAMAGED)
def test_damaged_file_is_never_written(yaml_file, damage, command):
    execute_command("task add seed", yaml_file)      # something to undo
    with open(yaml_file, "w") as fh:
        fh.write(_DAMAGED[damage])
    journal = _original_bytes(yaml_file + ".undo")

    out = execute_command("task " + command, yaml_file)

    assert out.startswith("Error"), out
    assert _original_bytes(yaml_file) == _DAMAGED[damage].encode()
    assert _original_bytes(yaml_file + ".undo") == journal


@pytest.mark.parametrize("damage", _DAMAGED)
def test_write_tasks_refuses_a_damaged_file(yaml_file, make_task, damage):
    with open(yaml_file, "w") as fh:
        fh.write(_DAMAGED[damage])
    with pytest.raises(ValueError):
        write_tasks(yaml_file, [make_task()])
    assert _original_bytes(yaml_file) == _DAMAGED[damage].encode()


@pytest.mark.parametrize("damage", ["bad-field", "not-a-list"])
def test_read_tasks_still_never_raises(yaml_file, damage):
    with open(yaml_file, "w") as fh:
        fh.write(_DAMAGED[damage])
    assert read_tasks(yaml_file) == []


def test_failed_save_during_read_loses_nothing(yaml_file, monkeypatch):
    """A due waiting task makes the read itself save; that save may fail."""
    with open(yaml_file, "w") as fh:
        fh.write("taskpeasant_tasks:\n" + _GOOD
                 + "- {uuid: c3333333, description: due, status: waiting,"
                   " wait: '2000-01-01'}\n")
    real, calls = os.replace, []

    def fail_once(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(storage.os, "replace", fail_once)
    execute_command("task add new", yaml_file)

    assert [t.description for t in read_tasks(yaml_file)] == [
        "one", "due", "new"]


def test_edit_refuses_a_damaged_file(yaml_file, monkeypatch):
    from taskpeasant.__main__ import _cli_edit
    with open(yaml_file, "w") as fh:
        fh.write(_DAMAGED["bare-string"])
    monkeypatch.setenv("EDITOR", "false")
    monkeypatch.delenv("VISUAL", raising=False)

    _cli_edit(yaml_file, "a1111111")         # reports, does not raise

    assert _original_bytes(yaml_file) == _DAMAGED["bare-string"].encode()


_ONE = "taskpeasant_tasks:\n" + _GOOD


@pytest.mark.parametrize("extra", [
    "- buy milk\n", "-\n", "tasks: [build, test]\n",
    "tasks:\n- {name: build, annotations: 5}\n",
])
def test_reads_still_show_the_good_tasks(yaml_file, extra):
    """Only writers are strict; reads show what they showed before."""
    with open(yaml_file, "w") as fh:
        fh.write(_ONE + extra)
    assert [t.description for t in read_tasks(yaml_file)] == ["one"]


@pytest.mark.parametrize("content, kept", [
    ("taskpeasant_tasks: {}\n", []),
    ("taskpeasant_tasks: ''\n", []),
    ("taskpeasant_tasks: false\n", []),
    ("taskpeasant_tasks: {}\ntasks:\n" + _GOOD, ["one"]),
    (_ONE + "-\n", ["one"]),
])
def test_nothing_to_lose_can_be_written(yaml_file, content, kept):
    with open(yaml_file, "w") as fh:
        fh.write(content)
    out = execute_command("task add new", yaml_file)
    assert not out.startswith("Error"), out
    assert [t.description for t in read_tasks(yaml_file)] == kept + ["new"]


@pytest.mark.parametrize("content, detail", [
    (b"taskpeasant_tasks: [\n", "line 2"),
    (b"taskpeasant_tasks: \xff\n", "utf-8"),
    (b"taskpeasant_tasks:\n- {due: 2026-02-30}\n", "day"),
])
def test_error_names_the_file_and_the_problem(yaml_file, content, detail):
    with open(yaml_file, "wb") as fh:
        fh.write(content)
    out = execute_command("task add new", yaml_file)
    assert yaml_file in out and detail in out, out


def test_edit_reports_a_refused_save(yaml_file, monkeypatch):
    """The file is damaged while the editor is open."""
    import subprocess
    from taskpeasant.__main__ import _cli_edit
    execute_command("task add one", yaml_file)
    uuid = read_tasks(yaml_file)[0].uuid

    def damage(argv):
        with open(yaml_file, "a") as fh:
            fh.write("- buy milk\n")

    monkeypatch.setattr(subprocess, "call", damage)
    _cli_edit(yaml_file, uuid)               # reports, does not raise
    assert b"buy milk" in _original_bytes(yaml_file)
