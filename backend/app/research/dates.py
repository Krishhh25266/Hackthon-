from __future__ import annotations

from datetime import date, datetime
from email.utils import parsedate_to_datetime


def parse_publication_date(value: object) -> date | None:
    """Best-effort parse of provider date strings (ISO 8601 or RFC 2822). Unknown → None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(text).date()
    except (TypeError, ValueError, IndexError):
        return None
