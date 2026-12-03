"""Every data table in the app, server side. The rest of the module: `templates/_tables.html`
(picker and sortable-header markup), `static/tables.js` (loaded on every page: sorting, row
details, picker behavior, motion) and the "data tables" sections of style.css.

Most tables need nothing from here: tables.js makes any table's headers sort in the page and
gives its rows a details panel. Paginated tables (Leads, Emails, Activity) sort on the server
instead, with sort_state() and order_by() here and th() in _tables.html.

Column picker: every table shows an identifying column (the email) plus a column per lead field
and a few built-in columns of its own (status, next send, ...). Choices are stored per scope:
all lead tables share the "leads" scope, so showing a field in one shows it in the others too;
the emails log has its own. A column nobody has chosen falls back to that table's default: the
first few fields, and every built-in column.

Cells carry `data-col="<name>"` and are hidden by a generated stylesheet rather than by markup,
so tables that JavaScript draws later (the campaign's lead picker) follow the same rules.
"""

from __future__ import annotations

import json
import sqlite3

from markupsafe import Markup

from . import db

SCOPES = {"leads": "leads_columns", "emails": "emails_columns"}
DEFAULT_FIELDS = 4


def leads_fields(conn: sqlite3.Connection, where: str = "", params=()) -> list[str]:
    """Every field name of the leads `where` matches, in sheet order. `where` is a WHERE clause
    on the leads table (or empty)."""
    return [
        r[0]
        for r in conn.execute(
            f"SELECT j.key FROM (SELECT id, fields FROM leads {where}) l, json_each(l.fields) j"
            " WHERE json_valid(l.fields) GROUP BY j.key ORDER BY MIN(l.id * 1000000 + j.id)",
            params,
        ).fetchall()
    ]


def fields_of(rows) -> list[str]:
    """Field names across already loaded rows that have a `fields` JSON column, in order seen."""
    seen: dict[str, None] = {}
    for row in rows:
        for key in json.loads(row["fields"]):
            seen.setdefault(key, None)
    return list(seen)


def default_fields(fields: list[str], count: int = DEFAULT_FIELDS) -> list[str]:
    """The first few fields, skipping extra email columns (every table shows the email)."""
    return [f for f in fields if "email" not in f][:count]


def _key(scope: str) -> str:
    return SCOPES.get(scope, SCOPES["leads"])


def choices(conn: sqlite3.Connection, scope: str = "leads") -> dict[str, set[str]]:
    saved = db.get_kv(conn, _key(scope)) or {}
    if not isinstance(saved, dict):  # an older per-list format; start over
        saved = {}
    return {"shown": set(saved.get("shown", [])), "hidden": set(saved.get("hidden", []))}


def save_choices(
    conn: sqlite3.Connection, offered: list[str], checked: list[str], scope: str = "leads"
) -> None:
    """Record the picker's state: each column it offered is now explicitly shown or hidden.
    Columns other tables offer keep their earlier choice."""
    current = choices(conn, scope)
    checked_set = set(checked)
    for col in offered:
        on = col in checked_set
        (current["shown"] if on else current["hidden"]).add(col)
        (current["hidden"] if on else current["shown"]).discard(col)
    db.set_kv(conn, _key(scope), {k: sorted(v) for k, v in current.items()})


def reset(conn: sqlite3.Connection, scope: str = "leads") -> None:
    conn.execute("DELETE FROM kv WHERE key = ?", (_key(scope),))


def picker(
    conn: sqlite3.Connection,
    table: str,
    fields: list[str],
    builtins: dict[str, str],
    *,
    scope: str = "leads",
    default_count: int = DEFAULT_FIELDS,
) -> dict:
    """Everything the `column_picker` macro needs for one table. `table` is a CSS selector for it;
    `builtins` maps built-in column keys (always starting with "@") to their labels."""
    chosen = choices(conn, scope)
    defaults = default_fields(fields, default_count) + list(builtins)
    every = [*fields, *builtins]
    shown = [c for c in every if c in chosen["shown"] or (c not in chosen["hidden"] and c in defaults)]
    hidden = [c for c in every if c not in shown]
    return {
        "scope": scope,
        "table": table,
        "fields": fields,
        "builtins": builtins,
        "defaults": defaults,
        "shown": shown,
        "css": Markup("".join(f'{table} [data-col="{css_string(c)}"]{{display:none}}' for c in hidden)),
    }


def css_string(value: str) -> str:
    """Escape for a double-quoted CSS string: anything but letters, digits, _ and - becomes a hex
    escape, so a field name can't end the string or the <style> element."""
    return "".join(ch if ch.isascii() and (ch.isalnum() or ch in "_-") else f"\\{ord(ch):x} " for ch in value)


# --- sorting -------------------------------------------------------------------------------


def sort_state(args, allowed: list[str], default: tuple[str, bool], desc_first=()) -> dict:
    """The table's sort from the query string (`sort`, `dir`), limited to `allowed` columns.
    `desc_first` are columns that sort newest/largest first on their first click (dates)."""
    col = args.get("sort", "")
    if col not in allowed:
        return {"col": default[0], "desc": default[1], "is_default": True, "desc_first": set(desc_first)}
    desc = args.get("dir") == "desc"
    return {"col": col, "desc": desc, "is_default": (col, desc) == default, "desc_first": set(desc_first)}


def order_by(expr: str, desc: bool, params=()) -> tuple[str, list]:
    """ORDER BY terms for a column of mixed text: blanks last in either direction, numbers
    ("3810", "1,200") by value, text case-insensitively. `expr` may hold `?` placeholders, given
    in `params`; they are repeated for each use."""
    d = "DESC" if desc else "ASC"
    numeric = f"(({expr}) GLOB '*[0-9]*' AND ({expr}) NOT GLOB '*[^0-9.,+-]*')"
    terms = (
        f"(COALESCE(({expr}), '') = '') ASC, "
        f"CASE WHEN {numeric} THEN CAST(REPLACE(({expr}), ',', '') AS REAL) END {d}, "
        f"({expr}) COLLATE NOCASE {d}"
    )
    return terms, list(params) * 5


def field_path(field: str) -> str:
    """A JSON path for json_extract() that is safe for any field name (passed as a parameter)."""
    return '$."' + field.replace('"', '""') + '"'
