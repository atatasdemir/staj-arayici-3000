"""One-time fixes for rows that earlier versions stored wrongly.

Each step runs once per database file (`PRAGMA user_version` counts them), when
the app or a scrape opens it. Add new steps at the end of `_STEPS`.
"""

from __future__ import annotations

import json
import sqlite3
from html import unescape

from internhunt.text import fold, strip_job_page_suffix

# Copied from the row being removed when the kept one has nothing there.
_FILLABLE = (
    "apply_url", "posted_date", "deadline", "employment_type", "description",
    "contact_email", "contact_phone", "company_url",
)


def run_repairs(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] >= len(_STEPS):
        return
    # The web app and a scrape can open the database at the same moment.
    conn.execute("BEGIN IMMEDIATE")
    done = conn.execute("PRAGMA user_version").fetchone()[0]
    for step in _STEPS[done:]:
        step(conn)
    conn.execute(f"PRAGMA user_version = {max(done, len(_STEPS))}")


def _clean_linkedin_titles(conn: sqlite3.Connection) -> None:
    """"X Stajyeri - Firma — Türkiye İş İlanları" -> "X Stajyeri".

    The page title was stored instead of the job title, so the same job was
    stored again under its real one; such pairs are merged.
    """
    rows = conn.execute("SELECT * FROM listings WHERE sources LIKE '%\"linkedin\"%'").fetchall()
    for row in rows:
        title = strip_job_page_suffix(unescape(row["title"]), row["company"])
        if title == row["title"]:
            continue
        key = "|".join(fold(part) for part in (row["company"], title, row["location"]))
        twin = conn.execute(
            "SELECT * FROM listings WHERE dedupe_key = ? AND id <> ?", (key, row["id"])
        ).fetchone()
        if twin is not None and not _merge(conn, row, twin):
            continue
        kept = row["id"] if twin is None or _touched(row) else twin["id"]
        conn.execute(
            "UPDATE listings SET title = ?, dedupe_key = ? WHERE id = ?", (title, key, kept)
        )


def _touched(row: sqlite3.Row) -> bool:
    """The user did something with this listing, so its row must survive."""
    return row["status"] not in ("new", "expired") or bool(row["starred"]) or bool(row["notes"])


def _merge(conn: sqlite3.Connection, row: sqlite3.Row, twin: sqlite3.Row) -> bool:
    """Fold one of two copies of a job into the other; False if both are the user's."""
    if _touched(row) and _touched(twin):
        return False
    keep, drop = (row, twin) if _touched(row) else (twin, row)
    fields = {name: keep[name] or drop[name] for name in _FILLABLE}
    for name in ("sources", "source_urls"):
        values = json.loads(keep[name] or "[]") + json.loads(drop[name] or "[]")
        fields[name] = json.dumps(list(dict.fromkeys(values)), ensure_ascii=False)
    fields["first_seen"] = min(keep["first_seen"], drop["first_seen"])
    fields["last_seen"] = max(keep["last_seen"], drop["last_seen"])
    if keep["status"] == "expired":
        fields["status"] = drop["status"]
    conn.execute("DELETE FROM listings WHERE id = ?", (drop["id"],))
    sets = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(f"UPDATE listings SET {sets} WHERE id = ?", [*fields.values(), keep["id"]])
    return True


def _drop_closing_date_as_posted(conn: sqlite3.Connection) -> None:
    """Kariyer.net's closing date was also stored as the posting date.

    The real one was never stored, so it stays empty until the page is read again.
    """
    conn.execute(
        "UPDATE listings SET posted_date = NULL "
        "WHERE sources LIKE '%\"kariyernet\"%' AND posted_date = deadline"
    )


def _star_becomes_saved(conn: sqlite3.Connection) -> None:
    """The star is gone: an undecided starred listing becomes a saved one."""
    conn.execute("UPDATE listings SET status = 'saved' WHERE starred = 1 AND status IN ('new', 'expired')")
    conn.execute("UPDATE listings SET starred = 0")


_STEPS = (_clean_linkedin_titles, _drop_closing_date_as_posted, _star_becomes_saved)
