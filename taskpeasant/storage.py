"""
taskpeasant/storage.py
Read and write the taskpeasant_tasks: block inside a YAML file.
All other top-level keys are preserved exactly.
Thread-safe via a per-file lock so concurrent writers don't race.

YAML schema
───────────
TaskPeasant writes to a dedicated top-level key `taskpeasant_tasks:`:

    taskpeasant_tasks:
      - uuid: 8c2f...
        description: render final shot
        status: pending
        entry: 2026-04-17T14:30:00Z
        tags: [render, urgent]
      - uuid: ...

It never touches any other key. This is deliberate: it lets you embed
TaskPeasant inside a YAML file that already carries unrelated metadata
(project config, tags, Taskwarrior context, etc.) without risk of
collision. See docs/BACKWARDS_COMPAT.md for the full contract.
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional

if TYPE_CHECKING:
    from .urgency import UrgencyConfig

import yaml

from .task_model import Task

# ── Storage key used for the task list ───────────────────────────────────────
# Dedicated key so we never collide with sibling metadata
_TP_KEY = "taskpeasant_tasks"

# One lock per file path — avoids cross-file blocking
_file_locks: dict = {}
_meta_lock  = threading.Lock()

# Thread-local re-entry counter for the OS-level lock.
# fcntl.flock on POSIX is per-process and re-entrant (a second flock from the
# same process succeeds without waiting), but the Windows spin-wait sidecar
# would deadlock on re-entry from the same thread.  This counter lets the
# context manager skip acquisition when the calling thread already holds it.
_os_lock_depth: threading.local = threading.local()


@contextlib.contextmanager
def _posix_exclusive(lock_path: str):
    """Exclusive advisory lock via fcntl.flock.  Auto-released on process exit."""
    import fcntl
    with open(lock_path, "w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        yield  # closing the file releases the flock automatically


@contextlib.contextmanager
def _win_exclusive(lock_path: str):
    """Exclusive lock via O_CREAT|O_EXCL spin-wait sidecar for Windows."""
    import time
    deadline = time.monotonic() + 30.0
    fd = None
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"[taskpeasant] Could not acquire write lock within 30 s: {lock_path}"
                )
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(lock_path)
        except OSError:
            pass


@contextlib.contextmanager
def _os_exclusive_lock(yaml_path: str):
    """
    Cross-process exclusive lock on *yaml_path* + '.lock'.

    POSIX: fcntl.flock(LOCK_EX) — automatically released if the process dies.
    Windows: O_CREAT|O_EXCL spin-wait sidecar (30 s timeout).

    Re-entrant within the same thread: the Windows spin-wait would deadlock on
    re-entry from the same thread, so we track depth and skip re-acquisition.
    Guards against future call paths where write_tasks is invoked from within
    an already-locked context.
    """
    depth_map: dict = getattr(_os_lock_depth, "by_path", None)
    if depth_map is None:
        _os_lock_depth.by_path = {}
        depth_map = _os_lock_depth.by_path

    if depth_map.get(yaml_path, 0) > 0:
        # Already holding the OS lock on this path in this thread.
        depth_map[yaml_path] += 1
        try:
            yield
        finally:
            depth_map[yaml_path] -= 1
        return

    lock_path = yaml_path + ".lock"
    depth_map[yaml_path] = 1
    try:
        if sys.platform == "win32":
            with _win_exclusive(lock_path):
                yield
        else:
            with _posix_exclusive(lock_path):
                yield
    finally:
        depth_map[yaml_path] -= 1


# mtime-keyed cache: (path, mtime) → [(id, uuid), ...]
# Invalidated automatically when any write bumps the file's mtime.
# Capped so files written to frequently during a long session don't accumulate
# stale entries for every unique mtime.
_id_cache: dict = {}
_ID_CACHE_MAX = 256


def _lock_for(path: str) -> threading.RLock:
    with _meta_lock:
        if path not in _file_locks:
            _file_locks[path] = threading.RLock()
        return _file_locks[path]


def _parse_iso(s: str):
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _parse_tasks(raw: dict, yaml_path: str, strict: bool = True) -> List[Task]:
    """
    Tasks held by a loaded YAML mapping.  With strict (writers), raises
    ValueError for anything a write would drop.  Without it (read_tasks),
    skips what is not a task.
    """
    def load(key: str) -> List[Task]:
        tasks = []
        for n, item in enumerate(raw[key], 1):
            where = f"{yaml_path}: entry {n} under {key}:"
            if item is None:            # a stray "-" holds nothing
                continue
            if not isinstance(item, dict):
                if not strict:
                    continue
                raise ValueError(f"{where} is not a mapping")
            try:
                tasks.append(Task.from_dict(item))
            except Exception as e:
                raise ValueError(f"{where} cannot be loaded ({e})") from e
        return tasks

    # Legacy fallback: old files where TP wrote directly to tasks:.  A
    # mapping under tasks: is the host app's own data.
    def legacy() -> List[Task]:
        return load("tasks") if isinstance(raw.get("tasks"), list) else []

    # Primary: dedicated TP key (no collision with sibling metadata)
    current = raw.get(_TP_KEY)
    if not isinstance(current, list):
        if strict and current not in (None, "", False, {}):
            raise ValueError(f"{yaml_path}: {_TP_KEY}: is not a list")
        return legacy()
    if strict:
        legacy()        # writes merge a tasks: list, so it must load too
    return load(_TP_KEY)


def _load_tasks(yaml_path: str, strict: bool = True) -> List[Task]:
    """
    read_tasks for callers that will write: a file that cannot be read
    raises instead of looking empty.  A missing file has no tasks.
    """
    with _lock_for(yaml_path):
        try:
            raw = yaml.safe_load(
                Path(yaml_path).read_text(encoding="utf-8")) or {}
        except FileNotFoundError:
            return []
        except (yaml.YAMLError, ValueError) as e:  # bad bytes, bad dates too
            raise ValueError(f"{yaml_path}: cannot be parsed: {e}") from e
        if not isinstance(raw, dict):
            raise ValueError(f"{yaml_path}: not a YAML mapping")
        tasks = _parse_tasks(raw, yaml_path, strict)

        # Auto-transition: waiting → pending when wait date has passed
        now = datetime.now(timezone.utc)
        changed = False
        for t in tasks:
            if t.status == "waiting" and t.wait:
                wait_dt = _parse_iso(t.wait)
                if wait_dt and wait_dt <= now:
                    t.status = "pending"
                    t.wait   = ""
                    changed  = True
        if changed:
            try:
                write_tasks(yaml_path, tasks)   # RLock allows re-entry
            except Exception as e:      # the next read will try again
                print(f"[taskpeasant.storage] could not save {yaml_path}: {e}")

        return tasks


def read_tasks(yaml_path: str) -> List[Task]:
    """
    Return all Task objects.  Reads from `taskpeasant_tasks:` first; falls
    back to legacy `tasks:` list for files written by very early versions.
    Never raises: an unreadable file is reported and gives [].
    """
    try:
        return _load_tasks(yaml_path, strict=False)
    except Exception as e:
        print(f"[taskpeasant.storage] read error: {e}")
        return []


def _atomic_write(p: Path, content: str) -> None:
    """Replace p in one step: a failed write leaves the old file intact."""
    fd, tmp_path = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, p)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def write_tasks(yaml_path: str, tasks: List[Task]) -> None:
    """
    Write task list to `taskpeasant_tasks:`.
    Any pre-existing `tasks:` mapping (used by host apps for unrelated
    metadata, e.g. Taskwarrior context tags) is NEVER touched.
    """
    lock = _lock_for(yaml_path)
    with lock:
        with _os_exclusive_lock(yaml_path):
            p = Path(yaml_path)
            # A file we cannot read as a mapping is someone else's: let the
            # parse error (or the one below) stop the write.
            try:
                current = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except FileNotFoundError:
                current = {}
            except yaml.YAMLError as e:
                raise ValueError(f"not overwriting {yaml_path}: not valid YAML") from e
            if not isinstance(current, dict):
                raise ValueError(f"not overwriting {yaml_path}: not a YAML mapping")
            _parse_tasks(current, yaml_path)    # refuse to drop unreadable tasks

            # Write only to the TP-specific key
            current[_TP_KEY] = [t.to_dict() for t in tasks]

            # Migrate legacy data: if tasks: is a list (old TP writes), move it
            # to taskpeasant_tasks: and restore tasks: to an empty dict so any
            # sibling lookup that expects a mapping still works on next load.
            if isinstance(current.get("tasks"), list):
                # Merge: keep any items not already in _TP_KEY
                existing_uuids = {t["uuid"] for t in current[_TP_KEY] if "uuid" in t}
                for item in current["tasks"]:
                    if isinstance(item, dict) and item.get("uuid") not in existing_uuids:
                        current[_TP_KEY].append(item)
                # Restore tasks: as empty dict so mapping lookups don't break
                current["tasks"] = {}

            content = yaml.dump(current, default_flow_style=False,
                                sort_keys=False, allow_unicode=True)
            _atomic_write(p, content)


def assign_ids(yaml_path: str, tasks: List[Task], config: Optional["UrgencyConfig"] = None) -> None:
    """
    Assign ephemeral integer IDs to pending/waiting tasks in-place.
    IDs are 1-based, sorted by urgency descending (mirrors Taskwarrior).
    Completed/deleted tasks get id=0.  Results are mtime-cached so a
    list + immediate action (task 3 done) resolves the same ID twice
    without re-sorting.

    config: optional UrgencyConfig forwarded to compute_urgency.  The
    cache key includes it so callers with different configs never see
    each other's ordering.
    """
    from ._vtags import annotate_virtual_tags
    from .urgency import compute_urgency

    # Virtual tags need the whole graph and must be present on cache hits
    # too, so annotate before the mtime-cache check.
    annotate_virtual_tags(tasks)

    try:
        mtime = os.path.getmtime(yaml_path)
    except OSError:
        mtime = 0.0

    # repr-keyed because UrgencyConfig holds an unhashable dict field
    key = (yaml_path, mtime, repr(config) if config is not None else None)
    if key not in _id_cache:
        active = [t for t in tasks if t.status in ("pending", "waiting")]
        for t in active:
            t.urgency_value = compute_urgency(t, config)
        active.sort(key=lambda t: -t.urgency_value)
        _id_cache[key] = [(i + 1, t.uuid) for i, t in enumerate(active)]
        if len(_id_cache) > _ID_CACHE_MAX:
            oldest = next(iter(_id_cache))
            if oldest != key:
                _id_cache.pop(oldest)

    uuid_to_id = {uuid: id_ for id_, uuid in _id_cache[key]}
    for t in tasks:
        t.id = uuid_to_id.get(t.uuid, 0)
