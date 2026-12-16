"""Display formatting for scraped text (Jinja filters; stored data is untouched).

Scraped text is untrusted. `format_description` builds its HTML from a fixed
set of tags and escapes every piece of source text *after* unescaping
entities, so `&lt;script&gt;` can never come back to life as markup.
"""

from __future__ import annotations

import html
import re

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
