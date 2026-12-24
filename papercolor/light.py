"""Estimate the photo windows around an Open-Meteo sunrise or sunset."""

from calendar import isleap
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import acos, cos, degrees, pi, radians, sin


@dataclass(frozen=True)
class LightWindow:
    event: datetime
    rising: bool
    start: datetime
    change: datetime
    end: datetime


def light_window(event: datetime, rising: bool, latitude: float) -> LightWindow | None:
    """Anchor geometric altitude offsets to the provider's horizon crossing.

    NOAA fractional-year declination and solar hour angle:
    https://gml.noaa.gov/grad/solcalc/solareqns.PDF
    Blue spans -6 to -4 degrees, golden spans -4 to +6 degrees.
    """
    if not -90 < latitude < 90:
        return None
    utc = event.astimezone(UTC)
    days = 366 if isleap(utc.year) else 365
    angle = 2 * pi / days * (utc.timetuple().tm_yday - 1 + (utc.hour - 12) / 24)
    decl = (
        0.006918 - 0.399912 * cos(angle) + 0.070257 * sin(angle)
        - 0.006758 * cos(2 * angle) + 0.000907 * sin(2 * angle)
        - 0.002697 * cos(3 * angle) + 0.001480 * sin(3 * angle)
    )
    lat = radians(latitude)

    def hour_angle(elevation: float) -> float:
        ratio = (sin(radians(elevation)) - sin(lat) * sin(decl)) / (cos(lat) * cos(decl))
        return degrees(acos(ratio))

    try:
        horizon = hour_angle(-0.833)
        # Four minutes per degree. Work in UTC across local offset changes.
        def crossing(elevation: float) -> datetime:
            minutes = round((hour_angle(elevation) - horizon) * (-4 if rising else 4))
            return (utc + timedelta(minutes=minutes)).astimezone(event.tzinfo)

        low, split, high = (crossing(h) for h in (-6, -4, 6))
    except ValueError:
        # The sun may not cross all three elevations at high latitudes.
        return None
    start, end = (low, high) if rising else (high, low)
    return LightWindow(event, rising, start, split, end)


def next_window(daily: dict, now: datetime, latitude: float) -> LightWindow | None:
    events = []
    for key in ("sunrise", "sunset"):
        for raw in daily.get(key) or []:
            if not raw:
                continue
            event = datetime.fromisoformat(raw)
            if event.tzinfo is None:
                event = event.replace(tzinfo=now.tzinfo)
            event = event.astimezone(now.tzinfo).replace(second=0, microsecond=0)
            window = light_window(event, key == "sunrise", latitude)
            if window and now.timestamp() < window.end.timestamp():
                events.append(window)
    return min(events, key=lambda w: w.start.timestamp(), default=None)
