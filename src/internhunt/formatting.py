"""Display formatting for scraped text (Jinja filters; stored data is untouched).

Scraped text is untrusted. `format_description` builds its HTML from a fixed
set of tags and escapes every piece of source text *after* unescaping
entities, so `&lt;script&gt;` can never come back to life as markup.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone

from markupsafe import Markup, escape

_BR_RE = re.compile(r"<br\s*/?\s*>", re.I)
# "•" always starts a bullet. "-" / "*" do unless doubled ("**bold**", "---")
# or followed by a digit without a space ("-5 derece").
_BULLET_RE = re.compile(r"^(?:•|[-*](?=\s)|[-*](?![-*\d]))\s*(.+)$")
_HEADING_RE = re.compile(r"^\*\*([^*]+)\*\*:?$")
_URL_RE = re.compile(r"""https?://[^\s<>"']+""", re.I)


def unescape_text(value: object) -> str:
    """Decode HTML entities, including double-encoded ones ("&amp;amp;").

    Returns a plain str on purpose: Jinja autoescaping still applies to it.
    """
    text = str(value or "")
    for _ in range(3):
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    return text


def _split_trailing_punctuation(url: str) -> tuple[str, str]:
    end = len(url)
    while end:
        char = url[end - 1]
        if char in ".,;:!?":
            end -= 1
        elif char == ")" and url[:end].count(")") > url[:end].count("("):
            end -= 1
        else:
            break
    return url[:end], url[end:]


def _inline(text: str) -> Markup:
    """Escape one line of text, turning http(s) URLs into links."""
    out: list[Markup] = []
    pos = 0
    for match in _URL_RE.finditer(text):
        url, trailing = _split_trailing_punctuation(match.group(0))
        out.append(escape(text[pos : match.start()]))
        out.append(
            Markup('<a href="{0}" target="_blank" rel="noopener">{0}</a>').format(url)
        )
        out.append(escape(trailing))
        pos = match.end()
    out.append(escape(text[pos:]))
    return Markup("").join(out)


def format_description(value: object) -> Markup:
    """Render a scraped description as paragraphs, line breaks, lists and links."""
    text = _BR_RE.sub("\n", unescape_text(value))
    blocks: list[Markup] = []
    paragraph: list[Markup] = []
    items: list[Markup] = []

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(Markup("<p>{}</p>").format(Markup("<br>").join(paragraph)))
            paragraph.clear()

    def flush_list() -> None:
        if items:
            lis = Markup("").join(Markup("<li>{}</li>").format(i) for i in items)
            blocks.append(Markup("<ul>{}</ul>").format(lis))
            items.clear()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            # A blank line ends a paragraph; blank lines between bullets
            # should not split one list into many.
            flush_paragraph()
        elif heading := _HEADING_RE.match(line):
            flush_paragraph()
            flush_list()
            blocks.append(Markup("<h3>{}</h3>").format(_inline(heading.group(1))))
        elif bullet := _BULLET_RE.match(line):
            flush_paragraph()
            items.append(_inline(bullet.group(1)))
        else:
            flush_list()
            paragraph.append(_inline(line))

    flush_paragraph()
    flush_list()
    return Markup("\n").join(blocks)


# ------------------------------------------------------------------- dates

_MONTHS = ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara")


def _parse_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def format_date(value: object) -> str:
    """"2026-12-31" -> "31 Ara 2026"; anything that is not a date is returned as is."""
    parsed = _parse_date(value)
    if parsed is None:
        return str(value or "")
    return f"{parsed.day} {_MONTHS[parsed.month - 1]} {parsed.year}"


def format_datetime(value: object) -> str:
    """Stored UTC timestamp -> "31 Ara 2026 14:05" in the server's local time."""
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return str(value or "")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone()
    return f"{format_date(local.date())} {local:%H:%M}"


def days_until(value: object, today: date | None = None) -> int | None:
    """Days from today to a date (negative when past), or None if there is none."""
    parsed = _parse_date(value)
    if parsed is None:
        return None
    return (parsed - (today or date.today())).days


def is_recent(value: object, days: int, now: datetime | None = None) -> bool:
    """True when a stored UTC timestamp is less than `days` days old."""
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - parsed < timedelta(days=days)


def days_left_label(value: object) -> str:
    """"10 gün kaldı", "Bugün son gün", "Süresi geçti", or "" without a date."""
    left = days_until(value)
    if left is None:
        return ""
    if left < 0:
        return "Süresi geçti"
    return {0: "Bugün son gün", 1: "Yarın son gün"}.get(left, f"{left} gün kaldı")
