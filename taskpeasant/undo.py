"""
taskpeasant/undo.py
Undo journal — TaskPeasant's equivalent of Taskwarrior's undo.data.

The compat contract (§2) forbids writing any top-level YAML key other
than `taskpeasant_tasks:`, so the journal lives in a SIDECAR file next
to the tasks file: `<tasks>.yaml` → `<tasks>.yaml.undo`.

Journal format (YAML list, oldest first, capped at UNDO_LIMIT):

    - time: 2026-07-14T10:00:00Z
      op: done
      before: [{uuid: ..., status: pending, ...}]   # pre-mutation snapshots
      after:  [{uuid: ..., status: completed, ...}] # post-mutation snapshots

`task undo` reverts the most recent entry: every `before` snapshot is
restored by uuid, and uuids that only appear in `after` (creations) are
removed.

The journal is the only copy of purged tasks, so one that cannot be read
is never written to.  A mutation whose entry cannot be saved still goes
ahead and its message carries a warning; purge, which would lose the
task, records first and refuses instead.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

import yaml

from .storage import _atomic_write

UNDO_LIMIT = 100


def undo_path(yaml_path: str) -> str:
    return str(yaml_path) + ".undo"


def _is_entry(e) -> bool:
    """Whether undo can use this journal entry without losing any of it."""
    return isinstance(e, dict) and all(
        isinstance(e.get(side), list)
        and all(isinstance(d, dict) and d.get("uuid") for d in e[side])
        for side in ("before", "after"))


def _read_journal(yaml_path: str) -> list:
    """Journal entries; [] when there are none.  Raises when the file
    cannot be read or holds anything that is not a journal entry."""
    path = undo_path(yaml_path)
    try:
        journal = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (yaml.YAMLError, ValueError) as e:   # bad bytes, bad dates too
        problem = f"cannot be parsed: {e}"
    else:
        if journal is None:                     # an empty file
            return []
        if isinstance(journal, list) and all(map(_is_entry, journal)):
            return journal
        problem = "not a valid undo journal"
    raise ValueError(f"{path}: {problem}\nRepair this file or move it away. "
                     "It may hold the only copy of purged tasks.")


def _write_journal(yaml_path: str, journal: list) -> None:
    _atomic_write(Path(undo_path(yaml_path)),
                  yaml.dump(journal, default_flow_style=False,
                            sort_keys=False, allow_unicode=True))


def _append_entry(yaml_path: str, op: str, before: List[dict],
                  after: List[dict], limit: int = UNDO_LIMIT) -> None:
    journal = _read_journal(yaml_path)
    journal.append({
        "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "op": op,
        "before": [dict(d) for d in before],
        "after": [dict(d) for d in after],
    })
    _write_journal(yaml_path, journal[-limit:])


def record_undo(yaml_path: str, op: str,
                before: List[dict], after: List[dict],
                limit: int = UNDO_LIMIT) -> str:
    """Append one undo entry.  Never raises: returns "", or a warning for
    the caller to add to its message."""
    try:
        _append_entry(yaml_path, op, before, after, limit)
        return ""
    except Exception as e:
        return f"\nWarning: saved, but undo cannot revert this change: {e}"


def record_purge(yaml_path: str, victims: List[dict]) -> str:
    """Record tasks about to be purged.  Never raises: returns "", or an
    error that means the caller must not remove them."""
    try:
        _append_entry(yaml_path, "purge", victims, [])
        return ""
    except Exception as e:
        return f"Error: nothing was purged: {e}"


def cmd_undo(yaml_path: str) -> str:
    """Revert the most recent journaled operation."""
    from .storage import _load_tasks, write_tasks
    from .task_model import Task

    try:
        journal = _read_journal(yaml_path)
    except Exception as e:
        return f"Error: {e}"
    if not journal:
        return "No operations to undo."

    entry = journal.pop()
    before = entry.get("before") or []
    after = entry.get("after") or []

    tasks = _load_tasks(yaml_path)
    by_uuid = {t.uuid: i for i, t in enumerate(tasks)}

    restored = 0
    for snap in before:
        u = snap.get("uuid")
        if not u:
            continue
        t = Task.from_dict(snap)
        if u in by_uuid:
            tasks[by_uuid[u]] = t
        else:                          # task was purged — bring it back
            tasks.append(t)
        restored += 1

    before_uuids = {d.get("uuid") for d in before}
    created = {d.get("uuid") for d in after} - before_uuids
    if created:
        tasks = [t for t in tasks if t.uuid not in created]
        restored += len(created)

    write_tasks(yaml_path, tasks)
    warning = ""
    try:
        _write_journal(yaml_path, journal)
    except Exception as e:
        warning = ("\nWarning: the undo journal was not updated, so the next "
                   f"undo will repeat this one: {e}")

    op = entry.get("op", "change")
    return (f"Undid '{op}' — {restored} task"
            f"{'s' if restored != 1 else ''} restored.{warning}")
