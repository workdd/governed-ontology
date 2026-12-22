"""When a cron expression runs next. Five fields or an @name, in a time zone, as cron and Kubernetes read them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

_NAMES = {"@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *", "@weekly": "0 0 * * 0",
          "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *"}
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DAYS = {d: i for i, d in enumerate("sun mon tue wed thu fri sat".split())}
_YEARS = 5  # how far to look: 29 February comes back within it, except around 2100


def _field(text: str, lo: int, hi: int, names: dict[str, int] | None = None) -> set[int]:
    def number(s: str) -> int:
        n = (names or {}).get(s.lower())
        if n is None:
            if not (s.isascii() and s.isdigit()):
                raise ValueError(f"{s!r} is not a cron value")
            n = int(s)
        if not lo <= n <= hi:
            raise ValueError(f"{s} is outside {lo}-{hi}")
        return n

    out: set[int] = set()
    for part in text.split(","):
        span, slash, step = part.partition("/")
        if slash and not (step.isascii() and step.isdigit() and int(step) > 0):
            raise ValueError(f"{part!r} has a bad step")
        if span in ("*", "?"):
            first, last = lo, hi
        elif "-" in span:
            a, b = span.split("-", 1)
            first, last = number(a), number(b)
            if first > last:
                raise ValueError(f"{span!r} runs backwards")
        else:
            first = number(span)
            last = hi if slash else first
        out.update(range(first, last + 1, int(step) if slash else 1))
    return out


class Cron:
    """A parsed expression. Raises ValueError when it is not a cron expression."""

    def __init__(self, text: str):
        fields = _NAMES.get(text.strip().lower(), text).split()
        if len(fields) != 5:
            raise ValueError(f"{text!r} is not a cron expression of five fields")
        minute, hour, day, month, weekday = fields
        self.minutes, self.hours = sorted(_field(minute, 0, 59)), sorted(_field(hour, 0, 23))
        self.days, self.months = _field(day, 1, 31), _field(month, 1, 12, _MONTHS)
        self.weekdays = {d % 7 for d in _field(weekday, 0, 7, _DAYS)}  # 7 is Sunday too
        # cron runs on either day field when both are restricted, else on the restricted one
        self.every_hour = hour.startswith("*")
        self.either = not day.startswith(("*", "?")) and not weekday.startswith(("*", "?"))

    def _on(self, d: datetime) -> bool:
        day, weekday = d.day in self.days, d.isoweekday() % 7 in self.weekdays
        return d.month in self.months and (day or weekday if self.either else day and weekday)

    def next(self, after: datetime, zone: tzinfo = UTC) -> datetime | None:
        """The first run later than after, in UTC; None when there is none in the coming years."""
        after = after.astimezone(UTC)
        first = after.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        for n in range(366 * _YEARS):
            d = first + timedelta(days=n)
            if not self._on(d):
                continue
            found = []
            for h in self.hours:
                for m in self.minutes:
                    # an hour the clocks repeat in autumn runs twice only when the schedule names no hour
                    for fold in (0, 1) if self.every_hour else (0,):
                        local = d.replace(hour=h, minute=m)
                        at = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
                        # a time the clocks skip in spring does not come back as itself: no run then
                        if at > after and at.astimezone(zone).replace(tzinfo=None) == local:
                            found.append(at)
            if found:
                return min(found)
        return None


def zone_of(name: str | None) -> tzinfo:
    """A time zone by name, UTC by default. Raises ValueError when this machine does not know it."""
    if not name or name.upper() in ("UTC", "ETC/UTC"):
        return UTC
    try:
        return ZoneInfo(name)
    except (KeyError, OSError, ValueError) as e:  # ZoneInfoNotFoundError is a KeyError
        raise ValueError(f"unknown time zone {name!r}") from e
