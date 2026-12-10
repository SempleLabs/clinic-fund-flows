"""Month helpers. A month is always the text 'YYYY-MM'."""

from datetime import date, timedelta


def month_of(day: date) -> str:
    return f"{day:%Y-%m}"


def month_start(month: str) -> date:
    return date.fromisoformat(f"{month}-01")


def next_month_start(month: str) -> date:
    return (month_start(month) + timedelta(days=32)).replace(day=1)


def month_end(month: str) -> date:
    return next_month_start(month) - timedelta(days=1)


def days_in(month: str) -> list[date]:
    first, last = month_start(month), month_end(month)
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def month_name(month: str) -> str:
    return f"{month_start(month):%B %Y}"
