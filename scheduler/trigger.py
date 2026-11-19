"""When a scheduled task fires."""

from datetime import datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, field_validator

# minute, hour, day-of-month, month, day-of-week. 7 is also Sunday.
_FIELD_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))

# Stops an expression that never matches, like 31 February.
_SEARCH_LIMIT_MINUTES = 366 * 24 * 60

class Trigger(Protocol):
    """A schedule, reduced to the one question the clock asks."""

    def find_next_fire(self, after: datetime) -> datetime | None:
        """Find the first fire strictly after a time.

        Args:
            after: The time to search from.

        Returns:
            The next fire in UTC, or None if it never fires again.
        """


def _parse_field(spec: str, low: int, high: int) -> frozenset[int]:
    """Expand one cron field, such as `*`, `5`, `1-4`, `*/15` or `0,30`.

    Args:
        spec: The field text.
        low: The smallest allowed value.
        high: The largest allowed value.

    Returns:
        The values the field matches.

    Raises:
        ValueError: The field is malformed or out of range.
    """
    values: set[int] = set()

    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, _, step_text = part.partition("/")
            step = int(step_text)
            if step < 1:
                raise ValueError(f"step must be positive in cron field {spec!r}")
        if part == "*":
            start, end = low, high
        elif "-" in part:
            start_text, _, end_text = part.partition("-")
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(part)
        values.update(range(start, end + 1, step))

    if out_of_range := sorted(v for v in values if not low <= v <= high):
        raise ValueError(
            f"cron field {spec!r} out of range {low}-{high}: {out_of_range}"
        )
    return frozenset(values)


def _parse_expr(expr: str) -> tuple[frozenset[int], ...]:
    """Parse a five-field cron expression.

    Args:
        expr: The cron expression.

    Returns:
        The values of each field. Weekdays use 0 for Sunday.

    Raises:
        ValueError: The expression is malformed.
    """
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(
            f"cron expression needs 5 fields, got {len(parts)}: {expr!r}"
        )
    minutes, hours, days, months, weekdays = (
        _parse_field(part, low, high)
        for part, (low, high) in zip(parts, _FIELD_BOUNDS)
    )
    weekdays = frozenset(0 if day == 7 else day for day in weekdays)
    return minutes, hours, days, months, weekdays


def _match_minute(when: datetime, fields: tuple[frozenset[int], ...]) -> bool:
    """Check whether a wall-clock minute matches a parsed expression.

    Args:
        when: The wall-clock minute.
        fields: The parsed expression.

    Returns:
        True if the expression fires at that minute.
    """
    minutes, hours, days, months, weekdays = fields

    if when.minute not in minutes or when.hour not in hours:
        return False
    if when.month not in months:
        return False

    # Python counts Monday as 0, cron counts Sunday as 0.
    on_day = when.day in days
    on_weekday = (when.weekday() + 1) % 7 in weekdays

    # When both day fields are restricted, cron ORs them.
    if len(days) < 31 and len(weekdays) < 7:
        return on_day or on_weekday
    return on_day and on_weekday


class CronTrigger(BaseModel):
    """Standard five-field cron, read in the task's own time zone."""

    expr: str
    tz: str = "UTC"

    @field_validator("expr")
    @classmethod
    def _check_expr(cls, value: str) -> str:
        """Parse the expression now, so a typo fails where the task is declared.

        Args:
            value: The cron expression.

        Returns:
            The expression, unchanged.

        Raises:
            ValueError: The expression is malformed.
        """
        _parse_expr(value)
        return value

    @field_validator("tz")
    @classmethod
    def _check_tz(cls, value: str) -> str:
        """Check that the time zone exists.

        Args:
            value: The time zone name, such as "Europe/London".

        Returns:
            The name, unchanged.

        Raises:
            ValueError: The time zone is unknown.
        """
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as error:
            raise ValueError(f"unknown time zone: {value!r}") from error
        return value

    def find_next_fire(self, after: datetime) -> datetime:
        """Find the first fire strictly after a time.

        Args:
            after: The time to search from.

        Returns:
            The next fire in UTC.

        Raises:
            ValueError: The expression does not fire within a year.
        """
        zone = ZoneInfo(self.tz)
        fields = _parse_expr(self.expr)

        # Step a naive wall clock, so DST does not shift the schedule.
        local = after.astimezone(zone).replace(tzinfo=None, second=0, microsecond=0)

        for _ in range(_SEARCH_LIMIT_MINUTES):
            local += timedelta(minutes=1)
            if not _match_minute(local, fields):
                continue
            fire = local.replace(tzinfo=zone).astimezone(timezone.utc)
            # A repeated DST hour must not fire twice.
            if fire > after:
                return fire

        raise ValueError(f"cron expression never fires within a year: {self.expr!r}")


class OnceTrigger(BaseModel):
    """A single fire at a fixed time."""

    at: datetime

    @field_validator("at")
    @classmethod
    def _check_aware(cls, value: datetime) -> datetime:
        """Check that the time has a time zone.

        Args:
            value: The fire time.

        Returns:
            The time, unchanged.

        Raises:
            ValueError: The time has no time zone.
        """
        if value.tzinfo is None:
            raise ValueError("OnceTrigger.at needs a timezone")
        return value

    def find_next_fire(self, after: datetime) -> datetime | None:
        """Return the fire time if it is still ahead.

        Args:
            after: The time to search from.

        Returns:
            The fire time, or None once it has passed.
        """
        return self.at if self.at > after else None
