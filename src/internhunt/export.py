"""CSV export of the listings page (the "CSV indir" link)."""

from __future__ import annotations

import csv
import io
import json

CSV_COLUMNS = [
    "id", "kind", "title", "company", "location", "sources", "source_urls",
    "url", "apply_url", "posted_date", "deadline", "employment_type",
    "description", "contact_email", "contact_phone", "company_url",
    "first_seen", "last_seen", "status", "notes", "relevance",
]


def listings_csv(listings: list[dict]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for listing in listings:
        row = []
        for column in CSV_COLUMNS:
            value = listing[column]
            if column in ("sources", "source_urls"):
                value = json.dumps(value, ensure_ascii=False)
            row.append("" if value is None else value)
        writer.writerow(row)
    # With a BOM, so Turkish characters survive Excel's default encoding.
    return buffer.getvalue().encode("utf-8-sig")
