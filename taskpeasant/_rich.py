"""
taskpeasant/_rich.py
Rich renderers for the CLI display layer (__main__.py only).
Never called from execute_command() or any programmatic API path.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import List, Optional, TYPE_CHECKING

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

if TYPE_CHECKING:
    from ._taskrc import Taskrc

from ._dates import parse_date
from .task_model import Task
from .urgency import compute_urgency


# ── Shared ────────────────────────────────────────────────────────────────────

def _urgency_color(urg: float) -> str:
    if urg >= 10:
        return "bold red"
    if urg >= 5:
        return "yellow"
    if urg >= 1:
        return "cyan"
    return "dim"


def _due_color(due: str) -> str:
    if not due:
        return "white"
    now = datetime.now(timezone.utc)
    dt  = parse_date(due)
    if not dt:
        return "white"
    delta = (dt - now).total_seconds() / 86400
    if delta < 0:
        return "bold red"
    if delta < 1:
        return "red"
    if delta < 7:
        return "yellow"
    return "white"


# ── Report engine table ───────────────────────────────────────────────────────

def render_report(headers: List[str], rows: List[list], specs: List[str],
                  tasks: List[Task], conf=None) -> Table:
    """Rich Table for any report-engine result.  Per-cell styling for
    urgency and due; color rules (M7) hook in via `conf`."""
    table = Table(box=None, show_header=True, header_style="bold white",
                  padding=(0, 1), expand=False)
    for h, spec in zip(headers, specs):
        base = spec.partition(".")[0]
        justify = "right" if base in ("id", "urgency") else "left"
        style = {"uuid": "dim", "id": "bold cyan", "tags": "blue"}.get(base)
        table.add_column(h, justify=justify, style=style,
                         no_wrap=(base != "description"))

    from ._colors import style_for_task

    for row, t in zip(rows, tasks):
        row_style = style_for_task(t, conf)
        cells = []
        for text, spec in zip(row, specs):
            base = spec.partition(".")[0]
            if row_style:
                cells.append(text)      # rule style covers the whole row
            elif base == "urgency":
                cells.append(Text(text, style=_urgency_color(t.urgency_value)))
            elif base == "due":
                cells.append(Text(text, style=_due_color(t.due)))
            else:
                cells.append(text)
        table.add_row(*cells, style=row_style or None)
    return table


# ── Task list (task, task next, task all) ─────────────────────────────────────

def render_list(tasks: List[Task], show_status: bool = False) -> Table:
    """Rich Table for task list views."""
    table = Table(box=None, show_header=True, header_style="bold white",
                  padding=(0, 1), expand=False)
    table.add_column("ID",  style="bold cyan",  justify="right", width=4)
    table.add_column("UUID", style="dim",        width=9)
    table.add_column("Urg",  justify="right",    width=5)
    if show_status:
        table.add_column("Status", width=10)
    table.add_column("Description", min_width=20, max_width=40)
    table.add_column("Tags",   style="blue",      no_wrap=True)
    table.add_column("Due",                       no_wrap=True)

    for t in tasks:
        urg_str  = f"{t.urgency_value:.1f}"
        tag_str  = " ".join(f"+{tg}" for tg in t.tags)
        due_str  = t.due[:10] if t.due else ""
        active   = " ▶" if t.start else ""
        id_str   = str(t.id) if t.id else "—"
        desc     = Text(t.description[:40] + active)

        row = [
            id_str,
            t.uuid[:8],
            Text(urg_str, style=_urgency_color(t.urgency_value)),
        ]
        if show_status:
            row.append(t.status)
        row += [
            desc,
            tag_str,
            Text(due_str, style=_due_color(t.due)),
        ]
        table.add_row(*row)

    return table


# ── Info view ─────────────────────────────────────────────────────────────────

def render_info(t: Task) -> Panel:
    """Rich Panel for single task detail."""
    from rich.table import Table as RTable

    grid = RTable.grid(padding=(0, 2))
    grid.add_column(style="dim",        width=14)
    grid.add_column(style="bold white")

    def row(label, value):
        if value:
            grid.add_row(label, str(value))

    row("ID",          str(t.id) if t.id else "—")
    row("UUID",        t.uuid)
    row("Status",      t.status)
    row("Project",     t.project)
    row("Priority",    t.priority)
    row("Tags",        " ".join(f"+{tg}" for tg in t.tags))
    row("Virtual",     Text(" ".join(f"+{v}" for v in sorted(t.virtual_tags)), style="dim"))
    row("Due",         Text(t.due[:10] if t.due else "", style=_due_color(t.due)))
    row("Scheduled",   t.scheduled[:10] if t.scheduled else "")
    row("Wait",        t.wait[:10] if t.wait else "")
    row("Depends",     ", ".join(t.depends))
    row("Entry",       t.entry[:10] if t.entry else "")
    row("Modified",    t.modified[:10] if t.modified else "")
    row("Urgency",     Text(f"{t.urgency_value:.2f}", style=_urgency_color(t.urgency_value)))

    if t.annotations:
        grid.add_row("", "")
        grid.add_row("[dim]Annotations[/dim]", "")
        for a in t.annotations:
            date = a.get("entry", "")[:10]
            grid.add_row(f"  [dim]{date}[/dim]", a.get("description", ""))

    return Panel(grid, title=f"[bold]{t.description}[/bold]",
                 border_style="cyan", expand=False)


# ── History ───────────────────────────────────────────────────────────────────

def render_history(buckets: dict) -> Table:
    table = Table(box=None, show_header=True, header_style="bold white", padding=(0, 1))
    table.add_column("Year",  width=6)
    table.add_column("Month", width=10)
    table.add_column("Added",     justify="right", style="green",  width=7)
    table.add_column("Completed", justify="right", style="blue",   width=10)
    table.add_column("Deleted",   justify="right", style="red",    width=8)
    table.add_column("Net",       justify="right",                 width=6)

    import calendar as _cal
    prev_year = None
    for (year, month) in sorted(buckets):
        b        = buckets[(year, month)]
        net      = b["added"] - b["completed"] - b["deleted"]
        year_str = str(year) if year != prev_year else ""
        prev_year = year
        net_text = Text(str(net), style="green" if net >= 0 else "red")
        table.add_row(year_str, _cal.month_name[month],
                      str(b["added"]), str(b["completed"]), str(b["deleted"]), net_text)
    return table


# ── Ghistory ──────────────────────────────────────────────────────────────────

def render_ghistory(buckets: dict) -> Table:
    import calendar as _cal
    bar_width = 54
    max_val   = max(b["added"] + b["completed"] + b["deleted"] for b in buckets.values()) or 1

    table = Table(box=None, show_header=True, header_style="bold white", padding=(0, 1))
    table.add_column("Year",  width=6)
    table.add_column("Month", width=6)
    table.add_column("Activity", width=bar_width + 2)

    prev_year = None
    for (year, month) in sorted(buckets):
        b         = buckets[(year, month)]
        year_str  = str(year) if year != prev_year else ""
        prev_year = year
        scale     = bar_width / max_val
        bar       = Text()
        bar.append("+" * round(b["added"]     * scale), style="green")
        bar.append("X" * round(b["completed"] * scale), style="blue")
        bar.append("-" * round(b["deleted"]   * scale), style="red")
        table.add_row(year_str, _cal.month_name[month][:3], bar)

    return table


# ── Burndown ──────────────────────────────────────────────────────────────────

def render_burndown(series: list, dates: list) -> Text:
    """Color the burndown chart: X=red (pending), o=yellow (started),
    .=green (done).  `series` holds (pending, started, done) tuples."""
    height    = 15
    max_count = max((p + s + d for p, s, d in series), default=1) or 1
    y_step    = max_count / height

    out = Text()
    out.append(f"{'Daily Burndown':^{len(dates) * 3 + 6}}\n\n", style="bold white")

    def band(value, threshold):
        return value >= threshold if threshold > 0 else value > 0

    for row in range(height, -1, -1):
        threshold = row * y_step
        y_label   = f"{round(threshold):>3} |" if row % (height // 3) == 0 else "    |"
        out.append(y_label, style="dim")
        for (pending, started, done) in series:
            if band(done, threshold):
                out.append(".  ", style="green")
            elif band(done + started, threshold):
                out.append("o  ", style="yellow")
            elif band(pending + started + done, threshold):
                out.append("X  ", style="red")
            else:
                out.append("   ")
        out.append("\n")

    width = len(dates)
    out.append("    +" + "-" * (width * 3 - 1) + "\n", style="dim")
    out.append("     " + "".join(f"{d.strftime('%d'):<3}" for d in dates) + "\n", style="dim")
    month_parts = [d.strftime("%b") if d.day == 1 else "   " for d in dates]
    if any(d.day == 1 for d in dates):
        out.append("     " + "".join(f"{p:<3}" for p in month_parts).rstrip()
                   + "\n", style="dim")
    out.append("\n")
    out.append(". Done", style="green")
    out.append("   ")
    out.append("o Started", style="yellow")
    out.append("   ")
    out.append("X Pending", style="red")
    out.append("\n")
    return out


# ── Calendar ──────────────────────────────────────────────────────────────────

def render_calendar(tasks: List[Task],
                    conf: Optional["Taskrc"] = None) -> Text:
    """Calendar with Taskwarrior-style per-day color shading.

    Day cells, the week-number column, and the weekend day-of-week
    headers are colored via the color.calendar.* rules in `_colors.py`
    (see calendar_day_style / calendar_weeknumber_style).
    """
    import calendar as _cal
    from collections import defaultdict

    from ._calendar_grid import month_weeks
    from ._colors import calendar_day_style, calendar_weeknumber_style

    now   = datetime.now(timezone.utc)
    today = now.date()
    monday_first = bool(conf) and \
        conf.get("weekstart", "sunday").lower() == "monday"
    show_wn     = conf.get_bool("displayweeknumber", True) if conf else True
    show_legend = conf.get_bool("calendar.legend", True) if conf else True

    due_map: dict = defaultdict(list)
    scheduled_days: set = set()
    for t in tasks:
        if t.status != "pending":
            continue
        if t.due:
            d = parse_date(t.due)
            if d:
                due_map[d.date()].append(t)
        if t.scheduled:
            s = parse_date(t.scheduled)
            if s:
                scheduled_days.add(s.date())

    day_names   = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"] if monday_first \
        else ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
    weekend_idx = {5, 6} if monday_first else {0, 6}
    weeknum_style = calendar_weeknumber_style(conf)
    weekend_style = calendar_day_style({"WEEKEND"}, conf)
    gutter_w      = 3 if show_wn else 0
    block_width   = gutter_w + 20

    def day_flags(d) -> set:
        flags = set()
        if d in due_map:
            flags.add("DUE")
            if d < today:
                flags.add("OVERDUE")
        if d == today:
            flags.add("TODAY")
            if "DUE" in flags:
                flags.add("DUE_TODAY")
        if d in scheduled_days:
            flags.add("SCHEDULED")
        if d.weekday() >= 5:
            flags.add("WEEKEND")
        return flags

    def pad(t: Text, width: int) -> Text:
        if len(t.plain) < width:
            t.append(" " * (width - len(t.plain)))
        return t

    def render_month(year: int, month: int) -> list:
        header = Text(f"{_cal.month_name[month]} {year}".center(block_width),
                      style="bold white")
        head_row = Text(" " * gutter_w)
        for i, name in enumerate(day_names):
            head_row.append(name, style=weekend_style if i in weekend_idx
                             else "dim")
            if i < 6:
                head_row.append(" ")
        rows = [header, head_row]
        for week_num, week in month_weeks(year, month, monday_first):
            row = Text()
            if show_wn:
                row.append(f"{week_num:2d} ", style=weeknum_style)
            for i, d in enumerate(week):
                if d.month != month:
                    row.append("  ")
                else:
                    row.append(f"{d.day:2d}",
                              style=calendar_day_style(day_flags(d), conf))
                if i < 6:
                    row.append(" ")
            rows.append(row)
        while len(rows) < 8:
            rows.append(Text(""))
        return rows

    months, y, m = [], now.year, now.month
    for _ in range(3):
        months.append(render_month(y, m))
        m += 1
        if m > 12:
            m, y = 1, y + 1

    max_rows = max(len(b) for b in months)
    for b in months:
        while len(b) < max_rows:
            b.append(Text(""))

    out = Text()
    for i in range(max_rows):
        for j, blk in enumerate(months):
            last = j == len(months) - 1
            cell = blk[i] if last else pad(blk[i].copy(), block_width)
            out.append_text(cell)
            if not last:
                out.append("   ")
        out.append("\n")

    upcoming = sorted(d for d in due_map if d >= today)
    if upcoming:
        out.append("\nDue this period:\n", style="bold white")
        for d in upcoming[:10]:
            for t in due_map[d]:
                color = "red" if d == today else "yellow" if (d - today).days < 7 else "white"
                out.append(f"  {d.strftime('%Y-%m-%d')}  ", style=f"bold {color}")
                out.append(t.description + "\n")

    if show_legend:
        out.append("\nLegend: ", style="bold white")
        swatches = [
            ("today", calendar_day_style({"TODAY"}, conf)),
            ("weekend", weekend_style),
            ("due", calendar_day_style({"DUE"}, conf)),
            ("due-today", calendar_day_style({"DUE", "TODAY", "DUE_TODAY"}, conf)),
            ("overdue", calendar_day_style({"DUE", "OVERDUE"}, conf)),
            ("scheduled", calendar_day_style({"SCHEDULED"}, conf)),
            ("weeknumber", weeknum_style),
        ]
        for i, (label, style) in enumerate(swatches):
            out.append(label, style=style)
            out.append(", " if i < len(swatches) - 1 else ".\n")

    return out


# ── Confirmation / error lines ────────────────────────────────────────────────

def _display_text(value: str, encoding: Optional[str]) -> str:
    """Keep status-line text printable in the CLI's output encoding.

    The value is only changed for display.  The original task description and
    error text remain untouched in storage and in the command result.
    """
    if not encoding:
        return value
    try:
        value.encode(encoding)
    except UnicodeEncodeError:
        return value.encode(encoding, errors="backslashreplace").decode(encoding)
    return value


def _status_line(symbol: str, fallback: str, msg: str, style: str) -> Text:
    encoding = getattr(sys.stdout, "encoding", None)
    prefix = symbol
    if encoding:
        try:
            (symbol + " ").encode(encoding)
        except UnicodeEncodeError:
            prefix = fallback

    t = Text()
    t.append(f"{prefix} ", style=style)
    t.append(_display_text(msg, encoding))
    return t


def confirm(msg: str) -> Text:
    return _status_line("✓", "OK", msg, "bold green")


def error(msg: str) -> Text:
    return _status_line("✗", "ERROR", msg, "bold red")
