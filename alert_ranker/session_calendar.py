"""Equity market session calendar — the authority on whether a session exists.

Measured on the VPS (2026-09-01): a market holiday can still return intraday
bars while having no session and no daily bar (2025-11-27 returned 23 AAPL
one-minute bars). Presence of bars therefore proves nothing about whether the
market was open, and session boundaries must come from a calendar.

The regular session also moves in UTC across daylight saving (13:30-20:00Z
under EDT, 14:30-21:00Z under EST) and shortens to a 13:00 ET close on early
closes such as 2025-11-28 and 2025-12-24. Both are handled by converting the
calendar's exchange-local times through the exchange timezone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Protocol
from zoneinfo import ZoneInfo

import httpx

__all__ = [
    "Session",
    "MarketSessionState",
    "SessionCalendar",
    "StaticSessionCalendar",
    "AlpacaSessionCalendar",
    "SessionCalendarError",
    "EXCHANGE_TIMEZONE",
    "REGULAR_CLOSE",
    "calendar_url",
    "nyse_session_for",
    "us_equity_rth_state",
]

EXCHANGE_TIMEZONE = "America/New_York"
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)


class SessionCalendarError(RuntimeError):
    """Raised when the calendar cannot be established. Never guessed around."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Session:
    """One regular trading session, with UTC boundaries."""

    date: date
    open: datetime
    close: datetime
    is_early_close: bool = False

    @property
    def minutes(self) -> int:
        return int((self.close - self.open).total_seconds() // 60)


@dataclass(frozen=True)
class MarketSessionState:
    """Fail-closed US-equity RTH status for one instant."""

    is_open: bool
    reason: str
    session: Session | None = None


class SessionCalendar(Protocol):
    async def session_for(self, day: date) -> Session | None:
        """The session for ``day``, or ``None`` when the market was closed."""
        ...


@dataclass
class StaticSessionCalendar:
    """In-memory calendar. Used by tests and by any caller with a fixed set."""

    sessions: dict[date, Session]

    @classmethod
    def from_sessions(cls, sessions: Iterable[Session]) -> "StaticSessionCalendar":
        return cls({session.date: session for session in sessions})

    async def session_for(self, day: date) -> Session | None:
        return self.sessions.get(day)


def _observed_fixed_holiday(year: int, month: int, day: int) -> date:
    holiday = date(year, month, day)
    if holiday.weekday() == 5:
        return holiday - timedelta(days=1)
    if holiday.weekday() == 6:
        return holiday + timedelta(days=1)
    return holiday


def _easter_sunday(year: int) -> date:
    """Return Gregorian Easter using the Meeus/Jones/Butcher algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, occurrence: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (occurrence - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    candidate = next_month - timedelta(days=1)
    return candidate - timedelta(days=(candidate.weekday() - weekday) % 7)


# One-off full closures named by an NYSE Group notice. Do not add a date
# that is not on such a notice. 2025-01-09 is the National Day of Mourning
# for President Jimmy Carter (NYSE Group, 2024-12-30).
_VERIFIED_SPECIAL_CLOSURES = {
    date(2025, 1, 9),
}


def _observed_new_years(year: int) -> date | None:
    """New Year's observance under NYSE Rule 7.2.

    A Saturday New Year's Day is not moved to the prior Friday. That Friday
    ends a yearly accounting period, and the published 2022 and 2028 calendars
    both say no New Year's holiday is observed.
    """
    holiday = date(year, 1, 1)
    if holiday.weekday() == 5:
        return None
    if holiday.weekday() == 6:
        return holiday + timedelta(days=1)
    return holiday


def _nyse_closed_days(year: int) -> set[date]:
    closed = {
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _easter_sunday(year) - timedelta(days=2),
        _last_weekday(year, 5, 0),
        _observed_fixed_holiday(year, 7, 4),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4),
        _observed_fixed_holiday(year, 12, 25),
    }
    new_years = _observed_new_years(year)
    if new_years is not None:
        closed.add(new_years)
    if year >= 2022:
        closed.add(_observed_fixed_holiday(year, 6, 19))
    closed.update(day for day in _VERIFIED_SPECIAL_CLOSURES if day.year == year)
    return closed


def _early_close_days(year: int) -> set[date]:
    """1:00 p.m. ET sessions named by the NYSE Group calendars for 2019-2028.

    The standing early closes are the Friday after Thanksgiving, July 3, and
    December 24, and only when that date is itself a trading session. July 3
    or December 24 is a full holiday, not an early close, when it is the
    observed Independence Day or Christmas. The Friday before a Sunday
    holiday (2021-07-02, 2022-12-23, 2027-07-02) stays a regular close.
    """
    closed = _nyse_closed_days(year)
    candidates = {
        _nth_weekday(year, 11, 3, 4) + timedelta(days=1),
        date(year, 7, 3),
        date(year, 12, 24),
    }
    return {day for day in candidates if day.weekday() < 5 and day not in closed}


def nyse_session_for(day: date) -> Session | None:
    """Return the NYSE regular session, including holidays and early closes."""
    if day.weekday() >= 5 or day in _nyse_closed_days(day.year):
        return None
    close = EARLY_CLOSE if day in _early_close_days(day.year) else REGULAR_CLOSE
    tz = ZoneInfo(EXCHANGE_TIMEZONE)
    open_local = datetime.combine(day, time(9, 30), tzinfo=tz)
    close_local = datetime.combine(day, close, tzinfo=tz)
    return Session(day, open_local.astimezone(timezone.utc), close_local.astimezone(timezone.utc), close < REGULAR_CLOSE)


def us_equity_rth_state(moment: datetime) -> MarketSessionState:
    """Return whether ``moment`` is inside the approved US-equity RTH session.

    This is the centralized alert/scanner session authority. It intentionally
    treats 09:30-16:00 ET (or the calendar early close) as the only approved
    alert window even when a particular option venue may quote later.

    Unknown/naive timestamps fail closed instead of assuming a timezone.
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        return MarketSessionState(False, "market_session_unknown")

    exchange_now = moment.astimezone(ZoneInfo(EXCHANGE_TIMEZONE))
    session = nyse_session_for(exchange_now.date())
    if session is None:
        return MarketSessionState(False, "market_closed")

    current = moment.astimezone(timezone.utc)
    if current < session.open:
        return MarketSessionState(False, "market_not_open", session)
    if current >= session.close:
        return MarketSessionState(False, "market_closed", session)
    return MarketSessionState(True, "", session)


def calendar_url(base_url: str) -> str:
    """Build the calendar URL from a configured API base.

    The deployed ``ALPACA_ENDPOINT`` already ends in ``/v2``; naively appending
    ``/v2/calendar`` produced a 404 during the evidence pass. Normalise so
    either spelling of the base works.
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise SessionCalendarError("calendar_unconfigured", "no API base URL configured")
    if base.endswith("/v2"):
        base = base[: -len("/v2")]
    return f"{base}/v2/calendar"


def parse_session(entry: dict[str, Any], tz_name: str = EXCHANGE_TIMEZONE) -> Session:
    """Convert one calendar entry (exchange-local strings) into a UTC session."""
    try:
        day = date.fromisoformat(str(entry["date"]))
        open_h, open_m = (int(part) for part in str(entry["open"]).split(":"))
        close_h, close_m = (int(part) for part in str(entry["close"]).split(":"))
    except (KeyError, ValueError, TypeError) as exc:
        raise SessionCalendarError("calendar_malformed", str(exc)) from exc

    tz = ZoneInfo(tz_name)
    open_local = datetime.combine(day, time(open_h, open_m), tzinfo=tz)
    close_local = datetime.combine(day, time(close_h, close_m), tzinfo=tz)
    if close_local <= open_local:
        raise SessionCalendarError(
            "calendar_malformed", f"{day}: close {close_local} not after open {open_local}"
        )
    return Session(
        date=day,
        open=open_local.astimezone(timezone.utc),
        close=close_local.astimezone(timezone.utc),
        is_early_close=time(close_h, close_m) < REGULAR_CLOSE,
    )


class AlpacaSessionCalendar:
    """Session calendar backed by the broker's read-only calendar endpoint.

    Read-only: this issues a single GET against the calendar path and touches
    no order, position or account endpoint.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        secret_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
        tz_name: str = EXCHANGE_TIMEZONE,
    ) -> None:
        self._url = calendar_url(base_url)
        self._headers = {
            "APCA-API-KEY-ID": api_key,
            "APCA-API-SECRET-KEY": secret_key,
            "Accept": "application/json",
        }
        self._client = client
        self._timeout = timeout
        self._tz_name = tz_name
        self._cache: dict[date, Session] = {}
        self._fetched_days: set[date] = set()

    async def session_for(self, day: date) -> Session | None:
        if day not in self._fetched_days:
            await self._load(day)
        return self._cache.get(day)

    async def _load(self, day: date) -> None:
        params = {"start": day.isoformat(), "end": day.isoformat()}
        client = self._client
        owns = client is None
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout)
        try:
            response = await client.get(self._url, params=params, headers=self._headers)
        except httpx.HTTPError as exc:
            raise SessionCalendarError("calendar_unavailable", str(exc)) from exc
        finally:
            if owns:
                await client.aclose()

        if response.status_code != 200:
            raise SessionCalendarError(
                "calendar_unavailable", f"HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise SessionCalendarError("calendar_malformed", str(exc)) from exc
        if not isinstance(payload, list):
            raise SessionCalendarError("calendar_malformed", "expected a list of sessions")

        # A holiday is simply absent from the response. Record the day as
        # fetched anyway so the absence is cached as "no session" rather than
        # retried into an accidental guess.
        for entry in payload:
            if not isinstance(entry, dict):
                raise SessionCalendarError("calendar_malformed", "non-object entry")
            session = parse_session(entry, self._tz_name)
            self._cache[session.date] = session
        self._fetched_days.add(day)
