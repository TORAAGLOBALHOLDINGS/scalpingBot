"""U.S. Equity & ETF Options (NYSE / Nasdaq / Cboe / OPRA) session, holiday, and 13:00 ET
early-close calendar.

Covers all standard NYSE/OPRA holidays with weekend observance rules:
* New Year's Day (Jan 1; observed Mon Jan 2 when Jan 1 is Sunday)
* Martin Luther King, Jr. Day (3rd Monday in January)
* Washington's Birthday / Presidents' Day (3rd Monday in February)
* Good Friday (Friday before Easter Sunday — Meeus/Jones/Butcher Gregorian algorithm)
* Memorial Day (last Monday in May)
* Juneteenth National Independence Day (June 19, observed Fri/Mon, from 2022+)
* Independence Day (July 4, observed Fri/Mon)
* Labor Day (1st Monday in September)
* Thanksgiving Day (4th Thursday in November)
* Christmas Day (Dec 25, observed Fri/Mon)

And official 13:00 ET early-close sessions:
* Day before Independence Day (July 3 when Mon-Thu and not an observed holiday)
* Day after Thanksgiving / Black Friday (Friday after 4th Thursday in November)
* Christmas Eve (Dec 24 when Mon-Thu)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
REGULAR_OPEN_MINUTES = 9 * 60 + 30  # 09:30 ET
REGULAR_CLOSE_MINUTES = 16 * 60  # 16:00 ET
EARLY_CLOSE_MINUTES = 13 * 60  # 13:00 ET
EARLY_CLOSE_FORCE_EXIT_MINUTES = 12 * 60 + 45  # 12:45 ET


@dataclass(frozen=True, slots=True)
class UsOptionsSessionInfo:
    local_date: date
    status: str  # "open" | "pre_market" | "after_hours" | "closed_holiday" | "closed_weekend"
    is_trading_day: bool
    is_open: bool
    is_early_close: bool
    open_hhmm: str
    close_hhmm: str
    reason: str | None = None


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th occurrence (1-based) of ``weekday`` (0=Mon..6=Sun) in ``year-month``."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    if month == 12:
        last = date(year, 12, 31)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher) for Western Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed(d: date) -> date:
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def us_options_holidays_for_year(year: int) -> dict[date, str]:
    holidays: dict[date, str] = {}

    # New Year's Day (NYSE does NOT close Fri Dec 31 when Jan 1 falls on Saturday)
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays[date(year, 1, 2)] = "new_years_day_observed"
    elif nyd.weekday() < 5:
        holidays[nyd] = "new_years_day"

    holidays[_nth_weekday_of_month(year, 1, 0, 3)] = "martin_luther_king_jr_day"
    holidays[_nth_weekday_of_month(year, 2, 0, 3)] = "washingtons_birthday"
    holidays[_easter_sunday(year) - timedelta(days=2)] = "good_friday"
    holidays[_last_weekday_of_month(year, 5, 0)] = "memorial_day"

    if year >= 2022:
        holidays[_observed(date(year, 6, 19))] = "juneteenth"

    holidays[_observed(date(year, 7, 4))] = "independence_day"
    holidays[_nth_weekday_of_month(year, 9, 0, 1)] = "labor_day"
    holidays[_nth_weekday_of_month(year, 11, 3, 4)] = "thanksgiving_day"
    holidays[_observed(date(year, 12, 25))] = "christmas_day"
    return holidays


def is_us_options_holiday(d: date) -> tuple[bool, str | None]:
    h = us_options_holidays_for_year(d.year).get(d)
    return (h is not None, h)


def is_us_options_early_close(d: date) -> tuple[bool, str | None]:
    """Return ``(True, reason)`` if ``d`` is a 13:00 ET NYSE/OPRA early-close session."""
    if d.weekday() >= 5:
        return False, None
    is_hol, _ = is_us_options_holiday(d)
    if is_hol:
        return False, None

    thanksgiving = _nth_weekday_of_month(d.year, 11, 3, 4)
    if d == thanksgiving + timedelta(days=1):
        return True, "black_friday_early_close"

    # July 3 early close when July 3 is Mon-Thu (when July 4 is Sat, July 3 is full holiday)
    if d.month == 7 and d.day == 3 and d.weekday() in {0, 1, 2, 3}:
        return True, "july_3_early_close"

    # Christmas Eve early close when Dec 24 is Mon-Thu (when Dec 25 is Sat, Dec 24 is full holiday)
    if d.month == 12 and d.day == 24 and d.weekday() in {0, 1, 2, 3}:
        return True, "christmas_eve_early_close"

    return False, None


def describe_us_options_session(now: datetime) -> UsOptionsSessionInfo:
    local = now.astimezone(NY)
    d = local.date()
    if local.weekday() >= 5:
        return UsOptionsSessionInfo(
            local_date=d,
            status="closed_weekend",
            is_trading_day=False,
            is_open=False,
            is_early_close=False,
            open_hhmm="09:30",
            close_hhmm="16:00",
            reason="weekend",
        )

    is_hol, hol_name = is_us_options_holiday(d)
    if is_hol:
        return UsOptionsSessionInfo(
            local_date=d,
            status="closed_holiday",
            is_trading_day=False,
            is_open=False,
            is_early_close=False,
            open_hhmm="09:30",
            close_hhmm="16:00",
            reason=hol_name,
        )

    early, early_reason = is_us_options_early_close(d)
    close_min = EARLY_CLOSE_MINUTES if early else REGULAR_CLOSE_MINUTES
    close_hhmm = "13:00" if early else "16:00"
    mins = local.hour * 60 + local.minute

    if mins < REGULAR_OPEN_MINUTES:
        return UsOptionsSessionInfo(
            local_date=d,
            status="pre_market",
            is_trading_day=True,
            is_open=False,
            is_early_close=early,
            open_hhmm="09:30",
            close_hhmm=close_hhmm,
            reason=early_reason,
        )
    if mins >= close_min:
        return UsOptionsSessionInfo(
            local_date=d,
            status="after_hours",
            is_trading_day=True,
            is_open=False,
            is_early_close=early,
            open_hhmm="09:30",
            close_hhmm=close_hhmm,
            reason=early_reason,
        )
    return UsOptionsSessionInfo(
        local_date=d,
        status="open",
        is_trading_day=True,
        is_open=True,
        is_early_close=early,
        open_hhmm="09:30",
        close_hhmm=close_hhmm,
        reason=early_reason,
    )
